// Parses an HTML string into a tree of DOM nodes
use super::dom::{self, AttrMap, Node};

pub struct HtmlParser {
    pos: usize,
    input: String,
}

impl HtmlParser {
    pub fn new(input: String) -> Self {
        HtmlParser { pos: 0, input }
    }

    pub fn parse(input: String) -> Vec<Node> {
        let mut parser = HtmlParser::new(input);
        parser.parse_nodes()
    }

    fn parse_nodes(&mut self) -> Vec<Node> {
        let mut nodes = vec![];
        loop {
            self.consume_whitespace();
            if self.eof() || self.starts_with("</") {
                break;
            }
            nodes.push(self.parse_node());
        }
        nodes
    }

    fn parse_node(&mut self) -> Node {
        if self.starts_with("<") {
            self.parse_element()
        } else {
            self.parse_text()
        }
    }

    fn parse_element(&mut self) -> Node {
        assert_eq!(self.consume_char(), '<');
        let tag_name = self.parse_tag_name();
        let attrs = self.parse_attributes();
        assert_eq!(self.consume_char(), '>');

        let children = self.parse_nodes();

        assert_eq!(self.consume_char(), '<');
        assert_eq!(self.consume_char(), '/');
        self.parse_tag_name();
        assert_eq!(self.consume_char(), '>');

        dom::element(tag_name, attrs, children)
    }

    fn parse_text(&mut self) -> Node {
        dom::text(self.consume_while(|c| c != '<'))
    }

    fn parse_tag_name(&mut self) -> String {
        self.consume_while(|c| matches!(c, 'a'..='z' | 'A'..='Z' | '0'..='9' | '-' | '_'))
    }

    fn parse_attributes(&mut self) -> AttrMap {
        let mut attrs = AttrMap::new();
        loop {
            self.consume_whitespace();
            if self.eof() || self.next_char() == '>' {
                break;
            }
            let (name, value) = self.parse_attr();
            attrs.insert(name, value);
        }
        attrs
    }

    fn parse_attr(&mut self) -> (String, String) {
        let name = self.parse_tag_name();
        assert_eq!(self.consume_char(), '=');
        let value = self.parse_attr_value();
        (name, value)
    }

    fn parse_attr_value(&mut self) -> String {
        let open = self.consume_char();
        assert!(open == '"' || open == '\'');
        let value = self.consume_while(|c| c != open);
        assert_eq!(self.consume_char(), open);
        value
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

    fn starts_with(&self, s: &str) -> bool {
        self.input[self.pos..].starts_with(s)
    }

    fn eof(&self) -> bool {
        self.pos >= self.input.len()
    }
}
