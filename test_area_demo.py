import unittest

from area_demo import area
from perimeter import perimeter

class TestArea(unittest.TestCase):
    def test_rectangle(self):
        self.assertEqual(area(3, 5), 15)

    def test_zero_width(self):
        self.assertEqual(area(0, 5), 0)

    def test_perimeter(self):
        self.assertEqual(perimeter(3, 5), 16)