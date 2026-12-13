//! Build and rank catalogue fields. Non-ASCII normalization stays with the host.
#![forbid(unsafe_code)]

const WORD_STARTS: u8 = 3;
const ANYWHERE: u8 = 4;
const RELATED: u8 = 5;

pub struct Text {
    pub literal: String,
    pub phrase: String,
    pub compact: String,
    pub joined: Vec<String>,
}

impl Text {
    /// ASCII subset of FoldedText.of. Python split includes VT and the four
    /// ASCII information separators. Apostrophes disappear before tokenization.
    pub fn ascii(mut literal: String) -> Self {
        literal.make_ascii_lowercase();
        let mut phrase = String::with_capacity(literal.len() + 1);
        let mut compact = String::with_capacity(literal.len());
        let mut joined = Vec::new();
        // Ampersands introduce a word inside the original whitespace chunk,
        // so split the original before expanding them.
        for chunk in literal.split(|c: char| c.is_whitespace() || ('\x1c'..='\x1f').contains(&c)) {
            let mut count = 0;
            let start = compact.len();
            let mut in_word = false;
            for ch in chunk.chars() {
                match ch {
                    '\'' | '`' => continue,
                    '&' => {
                        phrase.push_str(" and");
                        compact.push_str("and");
                        count += 1;
                        in_word = false;
                    }
                    c if c.is_ascii_alphanumeric() => {
                        if !in_word {
                            phrase.push(' ');
                            count += 1;
                        }
                        phrase.push(c);
                        compact.push(c);
                        in_word = true;
                    }
                    _ => in_word = false,
                }
            }
            if count > 1 {
                joined.push(compact[start..].to_owned());
            }
        }
        Self {
            literal,
            phrase,
            compact,
            joined,
        }
    }

    fn bare(&self) -> &str {
        if self.phrase.starts_with(" the ") {
            &self.phrase[4..]
        } else {
            &self.phrase
        }
    }
}

pub struct Token {
    phrase: String,
    joined: String,
    start: String,
    joined_start: String,
    prefix_only: bool,
}

impl Token {
    pub fn new(phrase: String) -> Self {
        let joined = phrase.replace(' ', "");
        Self {
            start: format!(" {phrase}"),
            joined_start: format!(" {joined}"),
            prefix_only: joined.len() <= 2 && joined.is_ascii(),
            phrase,
            joined,
        }
    }

    fn quality(&self, text: &Text) -> Option<u8> {
        if text.phrase.contains(&self.start)
            || text.joined.iter().any(|v| v.starts_with(&self.joined))
            || (self.joined != self.phrase && text.phrase.contains(&self.joined_start))
        {
            Some(WORD_STARTS)
        } else if !self.prefix_only && text.phrase.contains(&self.phrase) {
            Some(ANYWHERE)
        } else {
            None
        }
    }
}

pub struct Query {
    literal: String,
    tokens: Vec<Token>,
    start: String,
    compact: String,
}

impl Query {
    pub fn new(literal: String, phrases: Vec<String>) -> Self {
        let compact = phrases.join("").replace(' ', "");
        let start = format!(" {}", phrases.join(" "));
        Self {
            literal,
            tokens: phrases.into_iter().map(Token::new).collect(),
            start,
            compact,
        }
    }

    fn own(&self, text: &Text) -> Option<u8> {
        if self.tokens.is_empty() {
            return text.literal.contains(&self.literal).then_some(ANYWHERE);
        }
        let mut worst = WORD_STARTS;
        for token in &self.tokens {
            worst = worst.max(token.quality(text)?);
        }
        let bare = text.bare();
        if text.compact == self.compact
            || (text.phrase.starts_with(" the ")
                && text.compact.strip_prefix("the") == Some(&self.compact))
        {
            Some(0)
        } else if text.phrase.starts_with(&self.start) || bare.starts_with(&self.start) {
            Some(1)
        } else if text.phrase.contains(&self.start) {
            Some(2)
        } else {
            Some(worst)
        }
    }

    fn rank(&self, texts: &[Text], name: usize, related: &[usize]) -> Option<u8> {
        let title = &texts[name];
        if let Some(value) = self.own(title) {
            return Some(value);
        }
        if related.is_empty() {
            return None;
        }
        if let Some(best) = related.iter().filter_map(|&i| self.own(&texts[i])).min() {
            return Some(RELATED + best);
        }
        if self.tokens.is_empty() {
            return None;
        }
        let mut worst = WORD_STARTS;
        for token in &self.tokens {
            let best = std::iter::once(title)
                .chain(related.iter().map(|&i| &texts[i]))
                .filter_map(|field| token.quality(field))
                .min()?;
            worst = worst.max(best);
        }
        Some(RELATED + worst)
    }

    /// Count every match but retain only the best prefix needed for this page.
    pub fn page(
        &self,
        texts: &[Text],
        entries: &[Entry],
        offset: usize,
        limit: usize,
    ) -> (usize, Vec<usize>) {
        let keep = if offset >= entries.len() || limit == 0 {
            0
        } else {
            offset.saturating_add(limit).min(entries.len())
        };
        let mut matches = std::collections::BinaryHeap::new();
        let mut total = 0;
        for (pos, entry) in entries.iter().enumerate() {
            // Compilation contributors must match individually, never as a combined field.
            let rank = self.rank(texts, entry.name, entry.related()).or_else(|| {
                entry
                    .others
                    .iter()
                    .filter_map(|artist| self.rank(texts, entry.name, std::slice::from_ref(artist)))
                    .min()
                    .map(|r| r + RELATED)
            });
            if let Some(value) = rank {
                total += 1;
                let key = (value, texts[entry.name].bare(), pos);
                if matches.len() < keep {
                    matches.push(key);
                } else if matches.peek().is_some_and(|worst| key < *worst) {
                    *matches.peek_mut().unwrap() = key;
                }
            }
        }
        if offset >= total {
            return (total, Vec::new());
        }
        let page = matches
            .into_sorted_vec()
            .into_iter()
            .skip(offset)
            .map(|(_, _, pos)| pos)
            .collect();
        (total, page)
    }
}

/// All indices are checked when loading a generation.
pub struct Entry {
    pub name: usize,
    // Artist, album artist and album fit inline. Zero is the wire sentinel.
    pub fields: [usize; 3],
    pub others: Box<[usize]>,
}

impl Entry {
    pub fn related(&self) -> &[usize] {
        &self.fields[..self.fields.iter().position(|&v| v == 0).unwrap_or(3)]
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn folded(phrase: &str) -> Text {
        Text {
            literal: phrase.into(),
            phrase: format!(" {phrase}"),
            compact: phrase.replace(' ', ""),
            joined: Vec::new(),
        }
    }

    #[test]
    fn quality_and_article() {
        let q = Query::new("blue".into(), vec!["blue".into()]);
        for (name, rank) in [
            ("the blue", 0),
            ("blue sky", 1),
            ("kind of blue", 2),
            ("trueblue", 4),
        ] {
            assert_eq!(q.own(&folded(name)), Some(rank));
        }
        assert_eq!(
            Query::new("ar".into(), vec!["ar".into()]).own(&folded("heart")),
            None
        );
    }

    #[test]
    fn split_query_may_use_track_credits_but_not_unrelated_contributors() {
        let q = Query::new("jane fred".into(), vec!["jane".into(), "fred".into()]);
        let texts = [folded("collection"), folded("jane"), folded("fred")];
        let entries = [
            Entry {
                name: 0,
                fields: [0; 3],
                others: Box::new([1, 2]),
            },
            Entry {
                name: 0,
                fields: [1, 2, 0],
                others: Box::default(),
            },
        ];
        assert_eq!(q.page(&texts, &entries, 0, 20), (1, vec![1]));
    }

    #[test]
    fn pages_preserve_name_order_ties_and_total() {
        let q = Query::new("blue".into(), vec!["blue".into()]);
        let texts = ["blue z", "blue a", "the blue", "green", "blue"].map(folded);
        let entries = [0, 1, 2, 1, 3, 4, 0].map(|name| Entry {
            name,
            fields: [0; 3],
            others: Box::default(),
        });
        let expected = [2, 5, 1, 3, 0, 6];
        for offset in [0, 1, 3, 5, 6, 7, usize::MAX] {
            for limit in [0, 1, 2, 6, usize::MAX] {
                let (total, page) = q.page(&texts, &entries, offset, limit);
                assert_eq!(total, expected.len());
                assert_eq!(
                    page,
                    expected
                        .iter()
                        .copied()
                        .skip(offset)
                        .take(limit)
                        .collect::<Vec<_>>()
                );
            }
        }
    }
}
