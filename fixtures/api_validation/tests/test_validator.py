"""Public reproducible tests for the api_validation fixture."""

import unittest

from api_validation import OrderRequestValidator, PayloadValidationError


def _valid_payload() -> dict[str, object]:
    return {
        "request_id": "req-1001",
        "customer": {
            "email": "alice@example.com",
            "tier": "pro",
            "address": {"country": "US", "postal_code": "10001"},
        },
        "items": [
            {"sku": "SKU-01", "quantity": 2, "unit_price_cents": 1500},
        ],
        "discount_percent": 15,
    }


class TestOrderRequestValidator(unittest.TestCase):
    def setUp(self) -> None:
        self.validator = OrderRequestValidator()

    def test_valid_payload_and_boundary_values(self) -> None:
        payload = _valid_payload()
        payload["customer"] = {"email": "bob@example.com", "tier": "free"}
        payload["items"] = [
            {"sku": "SKU-MIN", "quantity": 1, "unit_price_cents": 0},
            {"sku": "SKU-MAX", "quantity": 1000, "unit_price_cents": 999},
        ]
        payload["discount_percent"] = 50

        order = self.validator.validate(payload)
        self.assertEqual(order.request_id, "req-1001")
        self.assertEqual(order.items[0].quantity, 1)
        self.assertEqual(order.items[1].quantity, 1000)
        self.assertEqual(order.discount_percent, 50.0)

    def test_missing_required_fields_raises_validation_error(self) -> None:
        with self.assertRaises(PayloadValidationError) as ctx:
            self.validator.validate({})
        fields = {issue.field for issue in ctx.exception.issues}
        self.assertIn("request_id", fields)
        self.assertIn("customer", fields)
        self.assertIn("items", fields)

    def test_boolean_rejected_for_numeric_fields(self) -> None:
        payload = _valid_payload()
        payload["items"] = [{"sku": "SKU-1", "quantity": True, "unit_price_cents": False}]
        payload["discount_percent"] = True

        with self.assertRaises(PayloadValidationError) as ctx:
            self.validator.validate(payload)
        fields = {issue.field for issue in ctx.exception.issues}
        self.assertIn("items[0].quantity", fields)
        self.assertIn("items[0].unit_price_cents", fields)
        self.assertIn("discount_percent", fields)

    def test_malformed_nested_address_raises_validation_error(self) -> None:
        payload = _valid_payload()
        payload["customer"] = {
            "email": "alice@example.com",
            "tier": "pro",
            "address": "123 Main Street",
        }
        with self.assertRaises(PayloadValidationError) as ctx:
            self.validator.validate(payload)
        fields = {issue.field for issue in ctx.exception.issues}
        self.assertIn("customer.address", fields)


if __name__ == "__main__":
    unittest.main()
