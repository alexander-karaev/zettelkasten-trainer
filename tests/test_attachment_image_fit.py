import base64
import io
import unittest

from PIL import Image

from services.trainer.anthropic_gateway import MAX_IMAGE_LONG_EDGE, MAX_IMAGE_PIXELS, _attachment_blocks


def _image_b64(size, image_format):
    out = io.BytesIO()
    Image.new("RGB", size, "white").save(out, format=image_format)
    return base64.b64encode(out.getvalue()).decode("ascii")


def _sent(media_type, data_b64):
    [block] = _attachment_blocks([{"media_type": media_type, "data_base64": data_b64}])
    return block


def _decoded(block):
    with Image.open(io.BytesIO(base64.b64decode(block["source"]["data"]))) as image:
        return image.size, image.format


class AttachmentImageFitTests(unittest.TestCase):
    def test_tall_screenshot_over_the_api_limit_is_shrunk_to_the_native_long_edge(self):
        block = _sent("image/png", _image_b64((1200, 9000), "PNG"))
        (width, height), image_format = _decoded(block)
        self.assertEqual(height, MAX_IMAGE_LONG_EDGE)
        self.assertEqual(width, int(1200 * MAX_IMAGE_LONG_EDGE / 9000))
        self.assertEqual(image_format, "PNG")
        self.assertEqual(block["source"]["media_type"], "image/png")

    def test_wide_jpeg_keeps_its_format(self):
        (width, height), image_format = _decoded(_sent("image/jpeg", _image_b64((5000, 1000), "JPEG")))
        self.assertEqual(width, MAX_IMAGE_LONG_EDGE)
        self.assertEqual(image_format, "JPEG")

    def test_square_image_is_capped_by_total_pixels(self):
        (width, height), _ = _decoded(_sent("image/png", _image_b64((2500, 2500), "PNG")))
        self.assertLessEqual(width * height, MAX_IMAGE_PIXELS)
        self.assertGreater(width * height, MAX_IMAGE_PIXELS * 0.99)

    def test_image_that_already_fits_is_sent_byte_for_byte(self):
        original = _image_b64((1920, 1080), "PNG")
        self.assertEqual(_sent("image/png", original)["source"]["data"], original)

    def test_pdf_is_never_touched(self):
        block = _sent("application/pdf", "JVBERi0=")
        self.assertEqual(block["type"], "document")
        self.assertEqual(block["source"]["data"], "JVBERi0=")


if __name__ == "__main__":
    unittest.main()
