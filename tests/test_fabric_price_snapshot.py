import importlib.util
from datetime import datetime, timezone
from pathlib import Path
import unittest

PATH = Path(__file__).resolve().parents[1] / "apps/migration-advisor/scripts/refresh-fabric-prices.py"
SPEC = importlib.util.spec_from_file_location("fabric_price_snapshot", PATH)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
NOW = datetime(2026, 11, 25, tzinfo=timezone.utc)


def meter(kind, **overrides):
    shapes = {
        "payg": ("Fabric Capacity", "Eventhouse Capacity Usage", "Eventhouse Capacity Usage CU", "Consumption", "1 Hour", 0.18),
        "reserved": ("Fabric Capacity Reservation", "Fabric Capacity", "Fabric Capacity CU", "Reservation", "1 Hour", 938),
        "storage": ("OneLake", "OneLake Storage Hot", "OneLake Storage Hot Data Stored", "Consumption", "1 GB/Month", 0.023),
    }
    product, sku, name, price_type, unit, price = shapes[kind]
    return {
        "productName": product, "skuName": sku, "meterName": name,
        "type": price_type, "unitOfMeasure": unit, "retailPrice": price,
        "currencyCode": "USD", "isPrimaryMeterRegion": True, "tierMinimumUnits": 0,
        "armRegionName": "westus3", "location": "US West 3",
        "meterId": kind, "effectiveStartDate": "2023-11-01T00:00:00Z",
        **({"reservationTerm": "1 Year"} if kind == "reserved" else {}),
        **overrides,
    }


class FabricPriceSnapshotTests(unittest.TestCase):
    def test_selects_current_primary_usd_meters_and_only_one_year_reservations(self):
        data = MODULE.snapshot([
            meter("payg"), meter("storage"), meter("reserved", isPrimaryMeterRegion=False),
            meter("payg", retailPrice=0.3, effectiveStartDate="2099-01-01T00:00:00Z"),
            meter("reserved", reservationTerm="3 Years", retailPrice=2814),
            meter("payg", currencyCode="EUR", retailPrice=0.2),
            meter("payg", isPrimaryMeterRegion=False, retailPrice=0.4),
            meter("storage", skuName="OneLake Cache", retailPrice=0.266),
        ], NOW)
        region = data["regions"][0]
        self.assertEqual(region["paygCUHour"], 0.18)
        self.assertEqual(region["reservedCUYear"], 938)
        self.assertEqual(region["storageGBMonth"], 0.023)
        self.assertEqual(region["meters"]["reserved"]["id"], "reserved")
        self.assertFalse(region["meters"]["reserved"]["primary"])

    def test_regions_are_independent_and_missing_meters_remain_unknown(self):
        data = MODULE.snapshot([
            meter("payg"), meter("reserved"),
            meter("payg", armRegionName="westeurope", retailPrice=0.204),
        ], NOW)
        regions = {item["id"]: item for item in data["regions"]}
        self.assertEqual(regions["westeurope"]["paygCUHour"], 0.204)
        self.assertIsNone(regions["westeurope"]["reservedCUYear"])
        self.assertIsNone(regions["westus3"]["storageGBMonth"])

    def test_ambiguous_invalid_or_empty_rates_fail_instead_of_publishing_a_price(self):
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            MODULE.snapshot([meter("payg"), meter("payg", retailPrice=0.2)], NOW)
        for value in [0, -1, float("nan"), True]:
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "Invalid"):
                MODULE.snapshot([meter("payg", retailPrice=value)], NOW)
        with self.assertRaisesRegex(ValueError, "No current"):
            MODULE.snapshot([meter("reserved")], NOW)


if __name__ == "__main__":
    unittest.main()
