mod html;
mod css;
mod style;
mod layout;
mod painter;

use layout::box_model::{Dimensions, Rect};

fn main() {
    let html_src = std::fs::read_to_string("sample.html").expect("sample.html not found");
    let css_src = std::fs::read_to_string("sample.css").expect("sample.css not found");

    // Step 1: Parse HTML → DOM tree
    let nodes = html::parser::HtmlParser::parse(html_src);
    let root = nodes.into_iter().next().expect("empty document");

    // Step 2: Parse CSS → Stylesheet
    let stylesheet = css::parser::CssParser::parse(css_src);

    // Step 3: Match CSS rules to DOM nodes → style tree
    let styled = style::matcher::style_tree(&root, &stylesheet);

    // Step 4: Compute layout → layout tree
    let viewport = Dimensions {
        content: Rect { x: 0.0, y: 0.0, width: 800.0, height: 0.0 },
        ..Default::default()
    };
    let layout_root = layout::box_model::layout_tree(&styled, viewport);

    // Step 5: Paint to canvas and save as PNG
    let bounds = Rect { x: 0.0, y: 0.0, width: 800.0, height: 600.0 };
    let canvas = painter::render::paint(&layout_root, bounds);
    canvas.save_png("output.png").expect("failed to save PNG");

    println!("Rendered to output.png");
}
