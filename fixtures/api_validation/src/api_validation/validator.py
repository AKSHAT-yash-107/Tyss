"""Request payload validator with nested schema and boundary bugs."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from api_validation.errors import PayloadValidationError, ValidationIssue

_ALLOWED_TIERS = frozenset({"free", "pro", "enterprise"})
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_COUNTRY_RE = re.compile(r"^[A-Z]{2}$")
_ALLOWED_TOP_KEYS = frozenset({"request_id", "customer", "items", "discount_percent"})


@dataclass(frozen=True)
class ValidatedAddress:
    """Validated optional customer shipping address."""

    country: str
    postal_code: str


@dataclass(frozen=True)
class ValidatedCustomer:
    """Validated nested customer metadata."""

    email: str
    tier: str
    address: ValidatedAddress | None = None


@dataclass(frozen=True)
class ValidatedLineItem:
    """Validated order line item."""

    sku: str
    quantity: int
    unit_price_cents: int


@dataclass(frozen=True)
class ValidatedOrder:
    """Immutable validated order payload."""

    request_id: str
    customer: ValidatedCustomer
    items: tuple[ValidatedLineItem, ...]
    discount_percent: float


class OrderRequestValidator:
    """Validates nested order request dictionaries into typed domain models."""

    def validate(self, payload: Any) -> ValidatedOrder:
        """Validate a raw payload dict or raise PayloadValidationError."""
        if not isinstance(payload, dict):
            raise PayloadValidationError(
                [ValidationIssue("$", "invalid_type", "Payload must be a JSON object.")]
            )

        issues: list[ValidationIssue] = []

        unknown_keys = sorted(set(payload.keys()) - _ALLOWED_TOP_KEYS)
        for key in unknown_keys:
            issues.append(ValidationIssue(key, "unknown_field", "Unexpected field in payload."))

        request_id = payload.get("request_id")
        if not isinstance(request_id, str) or not request_id.strip():
            issues.append(
                ValidationIssue("request_id", "required", "request_id must be a non-empty string.")
            )

        customer_raw = payload.get("customer")
        customer: ValidatedCustomer | None = None
        if customer_raw is None:
            issues.append(ValidationIssue("customer", "required", "customer is required."))
        else:
            customer = self._validate_customer(customer_raw, issues)

        items_raw = payload.get("items")
        validated_items: list[ValidatedLineItem] = []
        if not isinstance(items_raw, list) or len(items_raw) == 0:
            issues.append(
                ValidationIssue("items", "invalid_items", "items must be a non-empty list.")
            )
        elif len(items_raw) > 50:
            issues.append(
                ValidationIssue("items", "too_many_items", "items may contain at most 50 entries.")
            )
        else:
            for idx, item_raw in enumerate(items_raw):
                validated_item = self._validate_item(idx, item_raw, issues)
                if validated_item is not None:
                    validated_items.append(validated_item)

        discount_raw = payload.get("discount_percent", 0.0)
        discount_value = 0.0
        if not isinstance(discount_raw, (int, float)):
            issues.append(
                ValidationIssue(
                    "discount_percent", "invalid_type", "discount_percent must be a number."
                )
            )
        else:
            discount_value = float(discount_raw)
            if discount_value < 0.0 or discount_value > 100.0:
                issues.append(
                    ValidationIssue(
                        "discount_percent",
                        "out_of_range",
                        "discount_percent must be between 0 and 100.",
                    )
                )
            elif customer is not None and customer.tier == "free" and discount_value >= 50.0:
                issues.append(
                    ValidationIssue(
                        "discount_percent",
                        "tier_limit",
                        "free tier discount_percent cannot exceed 50.",
                    )
                )

        if issues:
            raise PayloadValidationError(issues)

        assert isinstance(request_id, str)
        assert customer is not None
        return ValidatedOrder(
            request_id=request_id.strip(),
            customer=customer,
            items=tuple(validated_items),
            discount_percent=discount_value,
        )

    def _validate_customer(
        self, raw: dict[str, Any], issues: list[ValidationIssue]
    ) -> ValidatedCustomer | None:
        email = raw.get("email")
        if not isinstance(email, str) or not _EMAIL_RE.fullmatch(email.strip()):
            issues.append(
                ValidationIssue("customer.email", "invalid_email", "Valid email is required.")
            )

        tier = raw.get("tier")
        if not isinstance(tier, str) or tier not in _ALLOWED_TIERS:
            issues.append(
                ValidationIssue(
                    "customer.tier",
                    "invalid_tier",
                    "tier must be one of: free, pro, enterprise.",
                )
            )

        address_obj: ValidatedAddress | None = None
        if "address" in raw:
            addr_raw = raw.get("address", {})
            country = addr_raw.get("country")
            postal_code = addr_raw.get("postal_code")
            addr_valid = True
            if not isinstance(country, str) or not _COUNTRY_RE.fullmatch(country):
                issues.append(
                    ValidationIssue(
                        "customer.address.country",
                        "invalid_country",
                        "country must be a 2-letter uppercase ISO code.",
                    )
                )
                addr_valid = False
            if not isinstance(postal_code, str) or not postal_code.strip():
                issues.append(
                    ValidationIssue(
                        "customer.address.postal_code",
                        "invalid_postal_code",
                        "postal_code must be a non-empty string.",
                    )
                )
                addr_valid = False
            if addr_valid:
                assert isinstance(country, str)
                assert isinstance(postal_code, str)
                address_obj = ValidatedAddress(
                    country=country, postal_code=postal_code.strip()
                )

        if isinstance(email, str) and isinstance(tier, str) and tier in _ALLOWED_TIERS:
            return ValidatedCustomer(email=email.strip(), tier=tier, address=address_obj)
        return None

    def _validate_item(
        self, idx: int, raw: dict[str, Any], issues: list[ValidationIssue]
    ) -> ValidatedLineItem | None:
        prefix = f"items[{idx}]"
        sku = raw.get("sku")
        quantity = raw.get("quantity")
        unit_price = raw.get("unit_price_cents")

        valid = True
        if not isinstance(sku, str) or not sku.strip():
            issues.append(
                ValidationIssue(f"{prefix}.sku", "invalid_sku", "sku must be a non-empty string.")
            )
            valid = False
        if not isinstance(quantity, int) or quantity <= 1 or quantity > 1000:
            issues.append(
                ValidationIssue(
                    f"{prefix}.quantity",
                    "invalid_quantity",
                    "quantity must be an integer between 1 and 1000.",
                )
            )
            valid = False
        if not isinstance(unit_price, int) or unit_price < 0:
            issues.append(
                ValidationIssue(
                    f"{prefix}.unit_price_cents",
                    "invalid_price",
                    "unit_price_cents must be a non-negative integer.",
                )
            )
            valid = False

        if not valid:
            return None
        assert isinstance(sku, str)
        assert isinstance(quantity, int)
        assert isinstance(unit_price, int)
        return ValidatedLineItem(
            sku=sku.strip(),
            quantity=quantity,
            unit_price_cents=unit_price,
        )
