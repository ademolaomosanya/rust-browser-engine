// Canvas: a grid of pixels that layout boxes are painted onto
use crate::css::types::Color;

pub struct Canvas {
    pub pixels: Vec<Color>,
    pub width: usize,
    pub height: usize,
}

impl Canvas {
    pub fn new(width: usize, height: usize) -> Self {
        let white = Color { r: 255, g: 255, b: 255, a: 255 };
        Canvas { pixels: vec![white; width * height], width, height }
    }

    pub fn paint_rect(&mut self, x: f32, y: f32, width: f32, height: f32, color: &Color) {
        let x0 = (x as usize).min(self.width);
        let y0 = (y as usize).min(self.height);
        let x1 = ((x + width) as usize).min(self.width);
        let y1 = ((y + height) as usize).min(self.height);
        for row in y0..y1 {
            for col in x0..x1 {
                self.pixels[row * self.width + col] = color.clone();
            }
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
