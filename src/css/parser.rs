// Parses a CSS string into a Stylesheet struct
use super::types::*;

pub struct CssParser {
    pos: usize,
    input: String,
}

impl CssParser {
    pub fn new(input: String) -> Self {
        CssParser { pos: 0, input }
    }

    pub fn parse(input: String) -> Stylesheet {
        let mut parser = CssParser::new(input);
        Stylesheet { rules: parser.parse_rules() }
    }

    fn parse_rules(&mut self) -> Vec<Rule> {
        let mut rules = vec![];
        loop {
            self.consume_whitespace();
            if self.eof() { break; }
            rules.push(self.parse_rule());
        }
        rules
    }

    fn parse_rule(&mut self) -> Rule {
        Rule {
            selectors: self.parse_selectors(),
            declarations: self.parse_declarations(),
        }
    }

    fn parse_selectors(&mut self) -> Vec<Selector> {
        let mut selectors = vec![];
        loop {
            selectors.push(Selector::Simple(self.parse_simple_selector()));
            self.consume_whitespace();
            match self.next_char() {
                ',' => { self.consume_char(); self.consume_whitespace(); }
                '{' => break,
                c => panic!("Unexpected character in selector list: {:?}", c),
            }
        }
        selectors.sort_by(|a, b| b.specificity().cmp(&a.specificity()));
        selectors
    }

    fn parse_simple_selector(&mut self) -> SimpleSelector {
        let mut sel = SimpleSelector { tag_name: None, id: None, class: vec![] };
        while !self.eof() {
            match self.next_char() {
                '#' => { self.consume_char(); sel.id = Some(self.parse_identifier()); }
                '.' => { self.consume_char(); sel.class.push(self.parse_identifier()); }
                '*' => { self.consume_char(); }
                c if valid_identifier_char(c) => { sel.tag_name = Some(self.parse_identifier()); }
                _ => break,
            }
        }
        sel
    }

    fn parse_declarations(&mut self) -> Vec<Declaration> {
        assert_eq!(self.consume_char(), '{');
        let mut declarations = vec![];
        loop {
            self.consume_whitespace();
            if self.next_char() == '}' { self.consume_char(); break; }
            declarations.push(self.parse_declaration());
        }
        declarations
    }

    fn parse_declaration(&mut self) -> Declaration {
        let name = self.parse_identifier();
        self.consume_whitespace();
        assert_eq!(self.consume_char(), ':');
        self.consume_whitespace();
        let value = self.parse_value();
        self.consume_whitespace();
        assert_eq!(self.consume_char(), ';');
        Declaration { name, value }
    }

    fn parse_value(&mut self) -> Value {
        match self.next_char() {
            '0'..='9' => self.parse_number_or_length(),
            '#' => self.parse_color(),
            _ => Value::Keyword(self.parse_identifier()),
        }
    }

    /// Parses a numeric value. If followed by a unit (e.g. `px`) it becomes
    /// a Length; otherwise it becomes a plain Number (e.g. `opacity: 0.5`).
    fn parse_number_or_length(&mut self) -> Value {
        let n = self.parse_float();
        if !self.eof() && valid_identifier_char(self.next_char()) {
            Value::Length(n, self.parse_unit())
        } else {
            Value::Number(n)
        }
    }

    fn parse_float(&mut self) -> f32 {
        self.consume_while(|c| c.is_ascii_digit() || c == '.').parse().unwrap()
    }

    fn parse_unit(&mut self) -> Unit {
        match self.parse_identifier().to_lowercase().as_str() {
            "px" => Unit::Px,
            u => panic!("Unknown unit: {}", u),
        }
    }

    fn parse_color(&mut self) -> Value {
        assert_eq!(self.consume_char(), '#');
        Value::ColorValue(Color {
            r: self.parse_hex_pair(),
            g: self.parse_hex_pair(),
            b: self.parse_hex_pair(),
            a: 255,
        })
    }

    fn parse_hex_pair(&mut self) -> u8 {
        let s = &self.input[self.pos..self.pos + 2];
        self.pos += 2;
        u8::from_str_radix(s, 16).unwrap()
    }

    fn parse_identifier(&mut self) -> String {
        self.consume_while(valid_identifier_char)
    }

    fn consume_whitespace(&mut self) {
        self.consume_while(|c| c.is_whitespace());
    }

    fn consume_while<F: Fn(char) -> bool>(&mut self, test: F) -> String {
        let mut result = String::new();
        while !self.eof() && test(self.next_char()) {
            result.push(self.consume_char());
        }
        result
    }

    fn consume_char(&mut self) -> char {
        let c = self.input[self.pos..].chars().next().unwrap();
        self.pos += c.len_utf8();
        c
    }

    fn next_char(&self) -> char {
        self.input[self.pos..].chars().next().unwrap_or('\0')
    }

    fn eof(&self) -> bool {
        self.pos >= self.input.len()
    }
}

fn valid_identifier_char(c: char) -> bool {
    matches!(c, 'a'..='z' | 'A'..='Z' | '0'..='9' | '-' | '_')
}
