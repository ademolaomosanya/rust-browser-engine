// Canvas: a pixel buffer that display commands are rasterized onto
use crate::css::types::{BlendMode, Color};

pub struct Canvas {
    pub pixels: Vec<Color>,
    pub width: usize,
    pub height: usize,
}

impl Canvas {
    /// New canvas filled with opaque white — used as the root surface.
    pub fn new(width: usize, height: usize) -> Self {
        let white = Color { r: 255, g: 255, b: 255, a: 255 };
        Canvas { pixels: vec![white; width * height], width, height }
    }

    /// New canvas filled with transparent black — used for offscreen SaveLayer surfaces.
    pub fn new_transparent(width: usize, height: usize) -> Self {
        let transparent = Color { r: 0, g: 0, b: 0, a: 0 };
        Canvas { pixels: vec![transparent; width * height], width, height }
    }

    /// Paint a filled rectangle using source-over compositing.
    pub fn paint_rect(&mut self, x: f32, y: f32, width: f32, height: f32, color: &Color) {
        let x0 = (x.max(0.0) as usize).min(self.width);
        let y0 = (y.max(0.0) as usize).min(self.height);
        let x1 = ((x + width).max(0.0) as usize).min(self.width);
        let y1 = ((y + height).max(0.0) as usize).min(self.height);
        for row in y0..y1 {
            for col in x0..x1 {
                let i = row * self.width + col;
                let dst = self.pixels[i].clone();
                self.pixels[i] = composite_pixel(color, &dst, 1.0, &BlendMode::Normal);
            }
        }
    }

    /// Composite an offscreen surface onto this canvas.
    ///
    /// `alpha`  — extra opacity factor applied to every source pixel (0.0–1.0)
    /// `blend`  — how the source color mixes with the destination before compositing
    pub fn composite(&mut self, src: &Canvas, alpha: f32, blend: &BlendMode) {
        for i in 0..self.pixels.len() {
            let dst = self.pixels[i].clone();
            self.pixels[i] = composite_pixel(&src.pixels[i], &dst, alpha, blend);
        }
    }

    pub fn save_png(&self, path: &str) -> Result<(), image::ImageError> {
        let mut img = image::ImageBuffer::new(self.width as u32, self.height as u32);
        for (x, y, pixel) in img.enumerate_pixels_mut() {
            let c = &self.pixels[y as usize * self.width + x as usize];
            *pixel = image::Rgba([c.r, c.g, c.b, c.a]);
        }
        img.save(path)
    }
}

/// Source-over compositing with an optional blend mode applied to the source color.
///
/// Formula from the chapter:
///   out_a = src_a + dst_a * (1 - src_a)
///   out_c = (blend(src_c) * src_a + dst_c * dst_a * (1 - src_a)) / out_a
fn composite_pixel(src: &Color, dst: &Color, opacity: f32, blend: &BlendMode) -> Color {
    // Work in linear [0, 1] floats
    let sa = src.a as f32 / 255.0 * opacity;
    let da = dst.a as f32 / 255.0;
    let (sr, sg, sb) = (src.r as f32 / 255.0, src.g as f32 / 255.0, src.b as f32 / 255.0);
    let (dr, dg, db) = (dst.r as f32 / 255.0, dst.g as f32 / 255.0, dst.b as f32 / 255.0);

    // Apply blend mode to derive the effective source color
    let (br, bg, bb) = match blend {
        BlendMode::Normal     => (sr, sg, sb),
        BlendMode::Multiply   => (sr * dr, sg * dg, sb * db),
        BlendMode::Difference => ((sr - dr).abs(), (sg - dg).abs(), (sb - db).abs()),
    };

    // Source-over alpha
    let out_a = sa + da * (1.0 - sa);
    if out_a < f32::EPSILON {
        return Color { r: 0, g: 0, b: 0, a: 0 };
    }

    Color {
        r: ((br * sa + dr * da * (1.0 - sa)) / out_a * 255.0).round().clamp(0.0, 255.0) as u8,
        g: ((bg * sa + dg * da * (1.0 - sa)) / out_a * 255.0).round().clamp(0.0, 255.0) as u8,
        b: ((bb * sa + db * da * (1.0 - sa)) / out_a * 255.0).round().clamp(0.0, 255.0) as u8,
        a: (out_a * 255.0).round().clamp(0.0, 255.0) as u8,
    }
}
