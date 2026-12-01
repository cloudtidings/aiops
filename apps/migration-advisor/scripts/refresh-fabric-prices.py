#!/usr/bin/env python3
"""Refresh the advisor's public USD regional Fabric retail price snapshot."""
import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
from urllib.parse import urlencode, urlparse
from urllib.request import urlopen

ENDPOINT = "https://prices.azure.com/api/retail/prices"
FILTER = (
    "serviceName eq 'Microsoft Fabric' and "
    "(skuName eq 'Eventhouse Capacity Usage' or "
    "(productName eq 'Fabric Capacity Reservation' and skuName eq 'Fabric Capacity') or "
    "(productName eq 'OneLake' and skuName eq 'OneLake Storage Hot'))"
)


def meter_kind(item):
    if item.get("currencyCode") != "USD":
        return None
    # Exact-region reservation offers can be nonprimary (for example West US 3).
    if item.get("type") != "Reservation" and not item.get("isPrimaryMeterRegion"):
        return None
    if item.get("tierMinimumUnits") != 0:
        return None
    if (
        item.get("productName") == "Fabric Capacity"
        and item.get("skuName") == "Eventhouse Capacity Usage"
        and item.get("meterName") == "Eventhouse Capacity Usage CU"
        and item.get("unitOfMeasure") == "1 Hour"
        and item.get("type") == "Consumption"
    ):
        return "payg"
    if (
        item.get("productName") == "Fabric Capacity Reservation"
        and item.get("skuName") == "Fabric Capacity"
        and item.get("meterName") == "Fabric Capacity CU"
        and item.get("unitOfMeasure") == "1 Hour"
        and item.get("type") == "Reservation"
        and item.get("reservationTerm") == "1 Year"
    ):
        # Reservation retailPrice covers the full term despite its "1 Hour" unit.
        return "reserved"
    if (
        item.get("productName") == "OneLake"
        and item.get("skuName") == "OneLake Storage Hot"
        and item.get("meterName") == "OneLake Storage Hot Data Stored"
        and item.get("unitOfMeasure") == "1 GB/Month"
        and item.get("type") == "Consumption"
    ):
        return "storage"
    return None


def snapshot(items, now):
    meters = {}
    for item in items:
        kind = meter_kind(item)
        region = item.get("armRegionName")
        price = item.get("retailPrice")
        effective = item.get("effectiveStartDate", "")
        if not kind or not region or not effective:
            continue
        if datetime.fromisoformat(effective.replace("Z", "+00:00")) > now:
            continue
        if isinstance(price, bool) or not isinstance(price, (int, float)) or not math.isfinite(price) or price <= 0:
            raise ValueError(f"Invalid {region} {kind} retail price")
        key = (region, kind)
        previous = meters.get(key)
        if previous and previous["effectiveStartDate"] == effective and previous["retailPrice"] != price:
            raise ValueError(f"Ambiguous {region} {kind} price")
        if not previous or effective > previous["effectiveStartDate"]:
            meters[key] = item
    regions = []
    for region in sorted({region for region, kind in meters if kind == "payg"}):
        payg = meters[(region, "payg")]
        reserved, storage = meters.get((region, "reserved")), meters.get((region, "storage"))
        detail = lambda item: {
            "id": item["meterId"], "effectiveFrom": item["effectiveStartDate"],
            "primary": item["isPrimaryMeterRegion"],
        } if item else None
        regions.append({
            "id": region, "label": payg["location"],
            "paygCUHour": payg["retailPrice"],
            "reservedCUYear": reserved["retailPrice"] if reserved else None,
            "storageGBMonth": storage["retailPrice"] if storage else None,
            "meters": {"payg": detail(payg), "reserved": detail(reserved), "storage": detail(storage)},
        })
    if not regions:
        raise ValueError("No current primary Fabric capacity meters were returned")
    return {
        "currency": "USD", "checkedAt": now.date().isoformat(),
        "source": ENDPOINT, "reservationTerm": "1 Year", "regions": regions,
    }


def fetch_items():
    url = ENDPOINT + "?" + urlencode({
        "api-version": "2023-01-01-preview", "$filter": FILTER,
    })
    items, visited = [], set()
    while url:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname != "prices.azure.com" or url in visited or len(visited) >= 10:
            raise ValueError("Unexpected retail price continuation")
        visited.add(url)
        with urlopen(url, timeout=60) as response:
            page = json.load(response)
        if not isinstance(page.get("Items"), list):
            raise ValueError("Invalid retail price response")
        items.extend(page["Items"])
        url = page.get("NextPageLink")
    return items


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "packages/frontend/src/fabricPricing.ts")
    args = parser.parse_args()
    data = snapshot(fetch_items(), datetime.now(timezone.utc))
    args.output.write_text(
        "// Generated by scripts/refresh-fabric-prices.py from the public Azure Retail Prices API.\n"
        "export const fabricPricing = " + json.dumps(data, indent=2, ensure_ascii=True) + " as const;\n",
        encoding="utf-8",
    )
    print(f"Refreshed {len(data['regions'])} regional USD price records ({data['checkedAt']}).")


if __name__ == "__main__":
    main()
