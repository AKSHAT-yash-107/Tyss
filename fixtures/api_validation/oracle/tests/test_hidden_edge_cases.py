"""Hidden edge-case tests for the api_validation fixture."""

import copy
import unittest

from api_validation import OrderRequestValidator, PayloadValidationError


class TestHiddenValidatorEdgeCases(unittest.TestCase):
    def setUp(self) -> None:
        self.validator = OrderRequestValidator()

    def test_non_dict_customer_and_item_elements_do_not_crash(self) -> None:
        payload = {
            "request_id": "req-2002",
            "customer": ["not-a-dict"],
            "items": ["bad-item", {"sku": "SKU-OK", "quantity": 2, "unit_price_cents": 100}],
        }
        with self.assertRaises(PayloadValidationError) as ctx:
            self.validator.validate(payload)
        fields = {issue.field for issue in ctx.exception.issues}
        self.assertIn("customer", fields)
        self.assertIn("items[0]", fields)

    def test_explicit_null_address_is_rejected_cleanly(self) -> None:
        payload = {
            "request_id": "req-2003",
            "customer": {"email": "a@b.com", "tier": "enterprise", "address": None},
            "items": [{"sku": "SKU-1", "quantity": 2, "unit_price_cents": 500}],
        }
        with self.assertRaises(PayloadValidationError) as ctx:
            self.validator.validate(payload)
        fields = {issue.field for issue in ctx.exception.issues}
        self.assertIn("customer.address", fields)

    def test_nan_and_inf_discount_rejected(self) -> None:
        for bad_discount in (float("nan"), float("inf"), float("-inf"), -0.1, 100.1):
            payload = {
                "request_id": "req-2004",
                "customer": {"email": "a@b.com", "tier": "enterprise"},
                "items": [{"sku": "SKU-1", "quantity": 2, "unit_price_cents": 500}],
                "discount_percent": bad_discount,
            }
            with self.assertRaises(PayloadValidationError) as ctx:
                self.validator.validate(payload)
            fields = {issue.field for issue in ctx.exception.issues}
            self.assertIn("discount_percent", fields)

    def test_free_tier_rejects_discount_above_50(self) -> None:
        payload = {
            "request_id": "req-2005",
            "customer": {"email": "a@b.com", "tier": "free"},
            "items": [{"sku": "SKU-1", "quantity": 2, "unit_price_cents": 500}],
            "discount_percent": 50.5,
        }
        with self.assertRaises(PayloadValidationError) as ctx:
            self.validator.validate(payload)
        fields = {issue.field for issue in ctx.exception.issues}
        self.assertIn("discount_percent", fields)

    def test_input_payload_is_not_mutated(self) -> None:
        payload = {
            "request_id": "  req-2006  ",
            "customer": {
                "email": " user@example.com ",
                "tier": "pro",
                "address": {"country": "GB", "postal_code": " SW1A 1AA "},
            },
            "items": [{"sku": " SKU-9 ", "quantity": 3, "unit_price_cents": 250}],
        }
        snapshot = copy.deepcopy(payload)
        order = self.validator.validate(payload)
        self.assertEqual(payload, snapshot)
        self.assertEqual(order.request_id, "req-2006")
        self.assertEqual(order.customer.email, "user@example.com")


if __name__ == "__main__":
    unittest.main()
