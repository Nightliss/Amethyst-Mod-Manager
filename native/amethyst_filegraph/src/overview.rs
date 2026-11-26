//! Whole-profile conflict overview, mirroring `Utils.ui.conflicts` and
//! `amethyst_backend.conflicts.overview` row for row.

use crate::graph::GraphSnapshot;
use crate::model::{ModFileRecord, Namespace, ProviderKind};
use serde::Serialize;
use std::collections::{BTreeSet, HashMap, HashSet};
use std::sync::atomic::{AtomicUsize, Ordering};

const FLAG_CONFLICT_IGNORED: u32 = 1 << 10;
const NO_WINNER: &str = "(no winner - disabled?)";

enum Token {
    Star,
    Any,
    Literal(char),
    Set { negated: bool, ranges: Vec<(char, char)> },
    Never,
}

pub struct Glob(Vec<Token>);

fn parse_class(stuff: &[char]) -> Vec<(char, char)> {
    // Mirrors how `re` reads the class that `fnmatch.translate` emits.
    let mut ranges = Vec::new();
    let mut i = 0;
    let read = |i: &mut usize| -> Option<char> {
        let c = *stuff.get(*i)?;
        *i += 1;
        if c == '\\' {
            let escaped = *stuff.get(*i)?;
            *i += 1;
            return Some(escaped);
        }
        Some(c)
    };
    while i < stuff.len() {
        let Some(low) = read(&mut i) else { break };
        if stuff.get(i) == Some(&'-') && i + 1 < stuff.len() {
            i += 1;
            let Some(high) = read(&mut i) else { break };
            ranges.push((low, high));
        } else {
            ranges.push((low, low));
        }
    }
    ranges
}

impl Glob {
    pub fn new(pattern: &str) -> Self {
        let pat: Vec<char> = pattern.chars().collect();
        let n = pat.len();
        let mut tokens: Vec<Token> = Vec::new();
        let mut i = 0;
        while i < n {
            let c = pat[i];
            i += 1;
            match c {
                '*' => {
                    if !matches!(tokens.last(), Some(Token::Star)) {
                        tokens.push(Token::Star);
                    }
                }
                '?' => tokens.push(Token::Any),
                '[' => {
                    let mut j = i;
                    if j < n && pat[j] == '!' {
                        j += 1;
                    }
                    if j < n && pat[j] == ']' {
                        j += 1;
                    }
                    while j < n && pat[j] != ']' {
                        j += 1;
                    }
                    if j >= n {
                        tokens.push(Token::Literal('['));
                        continue;
                    }
                    let negated_prefix = pat[i] == '!';
                    let raw: Vec<char> = pat[i..j].to_vec();
                    let mut stuff: Vec<char>;
                    if !raw.contains(&'-') {
                        stuff = Vec::new();
                        for &ch in &raw {
                            if ch == '\\' {
                                stuff.push('\\');
                            }
                            stuff.push(ch);
                        }
                    } else {
                        let mut chunks: Vec<Vec<char>> = Vec::new();
                        let mut start = i;
                        let mut k = if pat[i] == '!' { i + 2 } else { i + 1 };
                        loop {
                            let found = (k..j).find(|&x| pat[x] == '-');
                            let Some(found) = found else { break };
                            chunks.push(pat[start..found].to_vec());
                            start = found + 1;
                            k = found + 3;
                        }
                        let chunk = pat[start..j].to_vec();
                        if !chunk.is_empty() {
                            chunks.push(chunk);
                        } else if let Some(last) = chunks.last_mut() {
                            last.push('-');
                        }
                        let mut k = chunks.len().saturating_sub(1);
                        while k >= 1 {
                            if chunks[k - 1].last().copied() > chunks[k].first().copied() {
                                let tail: Vec<char> = chunks[k][1..].to_vec();
                                let previous = &mut chunks[k - 1];
                                previous.pop();
                                previous.extend(tail);
                                chunks.remove(k);
                            }
                            k -= 1;
                        }
                        stuff = Vec::new();
                        for (index, chunk) in chunks.iter().enumerate() {
                            if index > 0 {
                                stuff.push('-');
                            }
                            for &ch in chunk {
                                if ch == '\\' || ch == '-' {
                                    stuff.push('\\');
                                }
                                stuff.push(ch);
                            }
                        }
                    }
                    let mut escaped = Vec::new();
                    for &ch in &stuff {
                        if matches!(ch, '&' | '~' | '|') {
                            escaped.push('\\');
                        }
                        escaped.push(ch);
                    }
                    let stuff = escaped;
                    i = j + 1;
                    let _ = negated_prefix;
                    if stuff.is_empty() {
                        tokens.push(Token::Never);
                    } else if stuff == ['!'] {
                        tokens.push(Token::Any);
                    } else if stuff[0] == '!' {
                        tokens.push(Token::Set {
                            negated: true,
                            ranges: parse_class(&stuff[1..]),
                        });
                    } else {
                        tokens.push(Token::Set {
                            negated: false,
                            ranges: parse_class(&stuff),
                        });
                    }
                }
                other => tokens.push(Token::Literal(other)),
            }
        }
        Glob(tokens)
    }

    pub fn is_match(&self, text: &str) -> bool {
        let chars: Vec<char> = text.chars().collect();
        let tokens = &self.0;
        let (mut t, mut s) = (0usize, 0usize);
        let mut backtrack: Option<(usize, usize)> = None;
        loop {
            if t < tokens.len() {
                match &tokens[t] {
                    Token::Star => {
                        backtrack = Some((t, s));
                        t += 1;
                        continue;
                    }
                    token if s < chars.len() && single_matches(token, chars[s]) => {
                        t += 1;
                        s += 1;
                        continue;
                    }
                    _ => {}
                }
            } else if s == chars.len() {
                return true;
            }
            match backtrack {
                Some((star_t, star_s)) if star_s < chars.len() => {
                    backtrack = Some((star_t, star_s + 1));
                    t = star_t + 1;
                    s = star_s + 1;
                }
                _ => return false,
            }
        }
    }
}

fn single_matches(token: &Token, c: char) -> bool {
    match token {
        Token::Any => true,
        Token::Literal(l) => *l == c,
        Token::Set { negated, ranges } => {
            ranges.iter().any(|&(low, high)| low <= c && c <= high) != *negated
        }
        Token::Never | Token::Star => false,
    }
}

pub struct IgnoreRules {
    filenames: Vec<Glob>,
    folders: Vec<Glob>,
}

impl IgnoreRules {
    pub fn new(filenames: &[String], folders: &[String]) -> Self {
        Self {
            filenames: filenames.iter().map(|p| Glob::new(p)).collect(),
            folders: folders.iter().map(|p| Glob::new(p)).collect(),
        }
    }

    pub fn is_empty(&self) -> bool {
        self.filenames.is_empty() && self.folders.is_empty()
    }

    fn ignored(&self, path: &str) -> bool {
        let value = path.replace('\\', "/");
        let value = value.trim_matches('/').to_lowercase();
        if value.is_empty() {
            return false;
        }
        let parts: Vec<&str> = value.split('/').collect();
        let (name, folders) = parts.split_last().expect("non-empty split");
        self.filenames.iter().any(|g| g.is_match(name))
            || folders
                .iter()
                .any(|folder| self.folders.iter().any(|g| g.is_match(folder)))
    }
}

#[derive(Serialize)]
pub struct ModOverview {
    pub name: String,
    pub wins: u64,
    pub losses: u64,
    pub uncontested: u64,
    pub overrides: Vec<String>,
    pub overridden_by: Vec<String>,
    pub beaten_files: Vec<(String, u64)>,
    pub lost_files: Vec<(String, u64)>,
}

#[derive(Serialize)]
pub struct Overview {
    pub items: Vec<ModOverview>,
    pub relations: Vec<(String, String, u64)>,
}

fn text(display: &str, raw: &[u8]) -> String {
    if display.is_empty() {
        String::from_utf8_lossy(raw).into_owned()
    } else {
        display.to_owned()
    }
}

struct Context<'a> {
    snapshot: &'a GraphSnapshot,
    rules: &'a IgnoreRules,
    data_prefix: &'a str,
    data_prefix_lower: String,
    loose_beats_archive: bool,
    all_names: &'a HashSet<String>,
    selected: &'a HashSet<String>,
    identity_wins: HashMap<&'a str, Vec<&'a str>>,
    identity_losses: HashMap<&'a str, Vec<&'a str>>,
}

impl Context<'_> {
    fn display(&self, file: &ModFileRecord) -> String {
        let source = text(&file.source_display, &file.source_rel);
        let legacy = if file.legacy_rel.is_empty() {
            source.replace('\\', "/")
        } else {
            file.legacy_rel.replace('\\', "/")
        };
        let destination = text(&file.destination_display, &file.destination_key).replace('\\', "/");
        if file.namespace == Namespace::Root {
            let prefix = if self.data_prefix_lower.is_empty() {
                String::new()
            } else {
                format!("{}/", self.data_prefix_lower)
            };
            if !prefix.is_empty() && legacy.to_lowercase().starts_with(&prefix) {
                return legacy.chars().skip(prefix.chars().count()).collect();
            }
            return legacy;
        }
        let expected = if !self.data_prefix.is_empty() && !legacy.is_empty() {
            format!("{}/{}", self.data_prefix, legacy)
        } else if !self.data_prefix.is_empty() {
            self.data_prefix.to_owned()
        } else {
            legacy.clone()
        };
        if destination.to_lowercase() == expected.to_lowercase() {
            legacy
        } else {
            destination
        }
    }

    fn owners(&self, file: &ModFileRecord, namespace: Namespace) -> (Vec<String>, bool) {
        let providers = self
            .snapshot
            .providers(namespace, &file.target, &file.destination_key);
        let mut owners: Vec<String> = Vec::new();
        let mut active = false;
        for provider in providers {
            active |= provider.candidate_id == file.candidate_id;
            if owners.last().map(String::as_str) != Some(provider.mod_name.as_str()) {
                owners.push(provider.mod_name);
            }
        }
        (owners, active)
    }

    fn mod_overview(&self, name: &str) -> ModOverview {
        let mut files = self.snapshot.mod_files(name);
        files.extend(self.snapshot.archive_files(name));
        let identity_wins: &[&str] = self.identity_wins.get(name).map_or(&[], Vec::as_slice);
        let identity_losses: &[&str] = self.identity_losses.get(name).map_or(&[], Vec::as_slice);
        let mut wins = 0u64;
        let mut losses = 0u64;
        let mut uncontested = 0u64;
        let mut beaten_paths: HashMap<String, HashSet<String>> = HashMap::new();
        let mut lost_paths: HashMap<String, HashSet<String>> = HashMap::new();
        let mut losing_to: BTreeSet<String> = BTreeSet::new();
        for file in &files {
            let source = text(&file.source_display, &file.source_rel);
            let source_path = if file.legacy_rel.is_empty() {
                source.replace('\\', "/")
            } else {
                file.legacy_rel.replace('\\', "/")
            };
            if !self.rules.is_empty() && self.rules.ignored(&source_path) {
                continue;
            }
            let mut display = self.display(file);
            if display.is_empty() {
                continue;
            }
            let is_archive = file.provider_kind == ProviderKind::ArchiveMember;
            if is_archive {
                let normalised = source.replace('\\', "/");
                let archive = normalised.rsplit('/').next().unwrap_or("");
                display = format!("{archive} : {display}");
            }
            if file.flags & FLAG_CONFLICT_IGNORED != 0 {
                uncontested += 1;
                continue;
            }
            let mut lose = |winner: &str, display: &String| {
                losses += 1;
                if self.all_names.contains(winner) {
                    losing_to.insert(winner.to_owned());
                    if !self.selected.contains(winner) {
                        lost_paths
                            .entry(winner.to_owned())
                            .or_default()
                            .insert(display.clone());
                    }
                }
            };
            if !is_archive && !file.deployable {
                lose(NO_WINNER, &display);
                continue;
            }
            let (normal, normal_active) = self.owners(file, Namespace::Normal);
            let (root, root_active) = self.owners(file, Namespace::Root);
            let (archive, archive_active) = self.owners(file, Namespace::Archive);
            let active_candidate = normal_active || root_active || archive_active;
            let mut direct: Vec<(&str, &str, Namespace, Namespace)> = Vec::new();
            for (owners, namespace) in [
                (&normal, Namespace::Normal),
                (&root, Namespace::Root),
                (&archive, Namespace::Archive),
            ] {
                for pair in owners.windows(2) {
                    direct.push((&pair[0], &pair[1], namespace, namespace));
                }
            }
            if let (Some(n), Some(r)) = (normal.last(), root.last()) {
                direct.push((n, r, Namespace::Normal, Namespace::Root));
            }
            if self.loose_beats_archive
                && let (Some(a), Some(n)) = (archive.last(), normal.last())
            {
                direct.push((a, n, Namespace::Archive, Namespace::Normal));
            }
            let mut beaten: BTreeSet<&str> = direct
                .iter()
                .filter(|(loser, winner, _, wn)| {
                    *winner == name && *wn == file.namespace && *loser != name
                })
                .map(|(loser, ..)| *loser)
                .collect();
            let destination_involved = direct.iter().any(|(loser, winner, ln, wn)| {
                (*loser == name && *ln == file.namespace)
                    || (*winner == name && *wn == file.namespace)
            });
            if !destination_involved && file.conflict_status != 0 {
                beaten.extend(identity_wins.iter().copied());
            }
            if !beaten.is_empty() {
                wins += 1;
                for loser in &beaten {
                    if self.all_names.contains(*loser) {
                        beaten_paths
                            .entry((*loser).to_owned())
                            .or_default()
                            .insert(display.clone());
                    }
                }
            }
            let own = match file.namespace {
                Namespace::Normal => &normal,
                Namespace::Root => &root,
                Namespace::Archive => &archive,
            };
            let mut winner: Option<&String> = own.last();
            if file.namespace == Namespace::Normal && !root.is_empty() {
                winner = root.last();
            } else if file.namespace == Namespace::Archive
                && self.loose_beats_archive
                && !normal.is_empty()
                && normal.last().map(String::as_str) != Some(name)
            {
                winner = normal.last();
            }
            if let Some(winner) = winner.filter(|winner| winner.as_str() != name) {
                lose(winner, &display);
            } else if !destination_involved
                && file.conflict_status < 0
                && !identity_losses.is_empty()
            {
                let top = identity_losses.iter().max().expect("non-empty");
                lose(top, &display);
            } else if !is_archive && !active_candidate && beaten.is_empty() {
                lose(NO_WINNER, &display);
            } else if is_archive && !active_candidate && winner.is_none() {
                continue;
            } else if beaten.is_empty() {
                uncontested += 1;
            }
        }
        let beaten: BTreeSet<&String> = beaten_paths.keys().collect();
        ModOverview {
            name: name.to_owned(),
            wins,
            losses,
            uncontested,
            overrides: beaten.into_iter().cloned().collect(),
            overridden_by: losing_to.into_iter().collect(),
            beaten_files: beaten_paths
                .into_iter()
                .map(|(loser, paths)| (loser, paths.len() as u64))
                .collect(),
            lost_files: lost_paths
                .into_iter()
                .map(|(winner, paths)| (winner, paths.len() as u64))
                .collect(),
        }
    }
}

pub fn overview(
    snapshot: &GraphSnapshot,
    chosen: &[String],
    all_names: &[String],
    rules: &IgnoreRules,
    data_prefix: &str,
) -> Overview {
    let all_names: HashSet<String> = all_names.iter().cloned().collect();
    let selected: HashSet<String> = chosen.iter().cloned().collect();
    let state = snapshot.conflict_state();
    let mut identity_wins: HashMap<&str, Vec<&str>> = HashMap::new();
    let mut identity_losses: HashMap<&str, Vec<&str>> = HashMap::new();
    for edge in state.edges.iter().filter(|edge| edge.kind == "identity") {
        identity_wins
            .entry(edge.winner.as_str())
            .or_default()
            .push(edge.loser.as_str());
        if edge.winner != edge.loser {
            identity_losses
                .entry(edge.loser.as_str())
                .or_default()
                .push(edge.winner.as_str());
        }
    }
    let prefix = data_prefix.replace('\\', "/");
    let prefix = prefix.trim_matches('/').to_owned();
    let context = Context {
        snapshot,
        rules,
        data_prefix: &prefix,
        data_prefix_lower: prefix.to_lowercase(),
        loose_beats_archive: snapshot.loose_beats_archive(),
        all_names: &all_names,
        selected: &selected,
        identity_wins,
        identity_losses,
    };
    let next = AtomicUsize::new(0);
    let threads = std::thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(4)
        .min(chosen.len().max(1));
    let mut slots: Vec<Option<ModOverview>> = (0..chosen.len()).map(|_| None).collect();
    let results = std::sync::Mutex::new(&mut slots);
    std::thread::scope(|scope| {
        for _ in 0..threads {
            scope.spawn(|| {
                let mut local = Vec::new();
                loop {
                    let index = next.fetch_add(1, Ordering::Relaxed);
                    let Some(name) = chosen.get(index) else { break };
                    local.push((index, context.mod_overview(name)));
                    if local.len() >= 64 {
                        let mut guard = results.lock().expect("overview results");
                        for (i, value) in local.drain(..) {
                            guard[i] = Some(value);
                        }
                    }
                }
                let mut guard = results.lock().expect("overview results");
                for (i, value) in local.drain(..) {
                    guard[i] = Some(value);
                }
            });
        }
    });
    let items: Vec<ModOverview> = slots.into_iter().map(|slot| slot.expect("computed")).collect();
    let mut relations: HashMap<(String, String), u64> = HashMap::new();
    for item in &items {
        for (loser, count) in &item.beaten_files {
            relations.insert((item.name.clone(), loser.clone()), *count);
        }
        for (winner, count) in &item.lost_files {
            relations.insert((winner.clone(), item.name.clone()), *count);
        }
    }
    let mut relations: Vec<(String, String, u64)> = relations
        .into_iter()
        .map(|((winner, loser), count)| (winner, loser, count))
        .collect();
    relations.sort();
    Overview { items, relations }
}

#[cfg(test)]
mod tests {
    use super::{Glob, IgnoreRules};

    fn check(pattern: &str, text: &str, expected: bool) {
        assert_eq!(Glob::new(pattern).is_match(text), expected, "{pattern} vs {text}");
    }

    #[test]
    fn globs_follow_fnmatch() {
        check("*.txt", "readme.txt", true);
        check("*.txt", "readme.md", false);
        check("re?dme*", "readme.md", true);
        check("[!a]b", "cb", true);
        check("[!a]b", "ab", false);
        check("[a-c]x", "bx", true);
        check("[c-a]x", "bx", false);
        check("[]a]x", "]x", true);
        check("a[", "a[", true);
        check("**a**", "bab", true);
        check("", "", true);
        check("", "a", false);
    }

    #[test]
    fn ignore_rules_check_name_and_folders() {
        let rules = IgnoreRules::new(&["*.txt".to_owned()], &["fomod".to_owned()]);
        assert!(rules.ignored("Data\\Readme.TXT"));
        assert!(rules.ignored("fomod/info.xml"));
        assert!(!rules.ignored("meshes/a.nif"));
        assert!(!rules.ignored("/"));
    }
}
