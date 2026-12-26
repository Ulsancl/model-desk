from unittest import TestCase
from shipping import delivery_fee


class DeliveryTests(TestCase):
    def test_negative(self):
        with self.assertRaises(ValueError):
            delivery_fee(-1)

    def test_below_threshold(self):
        self.assertEqual(delivery_fee(49999), 3000)

    def test_at_threshold(self):
        self.assertEqual(delivery_fee(50000), 0)

    def test_above_threshold(self):
        self.assertEqual(delivery_fee(50001), 0)
