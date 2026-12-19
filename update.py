"""Publish attributable US vehicle configuration facts from the FuelEconomy.gov bulk feed."""

import argparse
import csv
import hashlib
import http.client
import io
import json
import re
import sys
import time
import urllib.error
import urllib.request
import zipfile
import zlib
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

FEED = "https://www.fueleconomy.gov/feg/epadata/vehicles.csv.zip"
FEED_CSV = "https://www.fueleconomy.gov/feg/epadata/vehicles.csv"
ARCHIVE_LIMIT = 20_000_000
CSV_LIMIT = 70_000_000
RETRY_DELAYS = (2, 8)
RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}
SOURCE_TITLE = "Courtesy of FuelEconomy.gov, U.S. Department of Energy and U.S. Environmental Protection Agency"
MAKES = {"Ford", "Honda", "Hyundai", "Mazda", "Toyota", "Volkswagen"}
FIELDS = {
    "make": "Make", "model": "Model", "trim": "Version", "year": "Model year",
    "generation": "Generation", "soldFrom": "First year sold", "soldThrough": "Last year sold",
    "body": "Body style", "fuel": "Fuel", "engine": "Engine", "gearbox": "Gearbox",
    "announced": "Announcement status", "note": "Version note", "photo": "Photograph",
}
CSV_FIELDS = {
    "id", "make", "model", "baseModel", "year", "fuelType", "displ", "cylinders", "drive",
    "trany", "comb08", "combA08", "atvType", "evMotor", "tCharger", "sCharger", "VClass",
    "createdOn", "modifiedOn",
}


def download_feed(url, limit):
    request = urllib.request.Request(url, headers={"User-Agent": "AutoMatch360-Catalogue/1.0"})
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                if response.geturl() != url:
                    raise ValueError("The approved feed redirected")
                length = response.headers.get("Content-Length")
                expected = int(length) if length is not None else None
                if expected is not None and expected > limit:
                    raise ValueError("The approved feed exceeded the download limit")
                payload = response.read(limit + 1)
                if len(payload) > limit:
                    raise ValueError("The approved feed exceeded the download limit")
                if expected is not None and len(payload) != expected:
                    raise ConnectionError("The approved feed returned an incomplete download")
                return payload
        except (OSError, http.client.HTTPException) as error:
            if isinstance(error, urllib.error.HTTPError):
                error.close()
                if error.code not in RETRYABLE_STATUS:
                    raise
            if attempt == len(RETRY_DELAYS):
                raise
            delay = RETRY_DELAYS[attempt]
            print(f"{url}: {error}; retrying in {delay}s", file=sys.stderr)
            time.sleep(delay)


def parse_vehicle_csv(file):
    with io.TextIOWrapper(file, encoding="utf-8-sig", newline="") as text:
        reader = csv.DictReader(text, strict=True)
        fields = reader.fieldnames or []
        if len(fields) != len(set(fields)) or not CSV_FIELDS.issubset(fields):
            raise ValueError("The source CSV schema changed")
        selected = []
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f"The source CSV has an incomplete vehicle row at line {reader.line_num}")
            if row["make"] in MAKES and (year := int(row["year"])) >= 2026:
                validate_vehicle_identity(row, year)
                selected.append(row)
    if not {row["make"] for row in selected}.issuperset(MAKES):
        raise ValueError("The approved feed is missing expected coverage")
    return selected


def rows_from_archive(payload):
    if len(payload) > ARCHIVE_LIMIT:
        raise ValueError("Feed archive exceeded the download limit")
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        member = archive.getinfo("vehicles.csv")
        if member.file_size > CSV_LIMIT:
            raise ValueError("Feed file exceeded the extraction limit")
        try:
            return parse_vehicle_csv(archive.open(member))
        except (RuntimeError, zlib.error) as error:
            # zipfile raises runtime errors for encryption and unsupported compression.
            raise ValueError(f"The feed archive could not be extracted: {error}") from error


def load_rows(path=None):
    if path:
        with Path(path).open("rb") as archive:
            return rows_from_archive(archive.read(ARCHIVE_LIMIT + 1))

    # Both links on the official bulk download page serve the same vehicle table.
    sources = ((FEED, ARCHIVE_LIMIT, rows_from_archive), (FEED_CSV, CSV_LIMIT, None))
    failures = []
    for url, limit, parse_archive in sources:
        try:
            payload = download_feed(url, limit)
            rows = parse_archive(payload) if parse_archive else parse_vehicle_csv(io.BytesIO(payload))
        except (OSError, http.client.HTTPException, ValueError, csv.Error, zipfile.BadZipFile, KeyError) as error:
            failures.append(f"{url}: {error}")
            print(failures[-1], file=sys.stderr)
        else:
            print(f"Verified FuelEconomy.gov source: {url}")
            return rows

    raise RuntimeError("No verified FuelEconomy.gov download was available. " + " | ".join(failures))


def epa_date(value):
    if not value:
        return None
    # The source uses an Eastern time timezone abbreviation and a local calendar date.
    clean = re.sub(r" [A-Z]{2,4} (\d{4})$", r" \1", value.strip())
    return datetime.strptime(clean, "%a %b %d %H:%M:%S %Y").date().isoformat()


def validate_vehicle_identity(row, year):
    row_id = row["id"]
    if not re.fullmatch(r"[0-9]+", row_id):
        raise ValueError("Invalid FuelEconomy.gov ID")
    if not row["model"].strip() or not 1984 <= year <= 2200:
        raise ValueError(f"Incomplete vehicle row {row_id}")


def facts(row, today):
    year = int(row["year"])
    validate_vehicle_identity(row, year)
    row_id = row["id"]
    trim = row["model"].strip()
    name = row["baseModel"].strip() or trim
    fuel_name = row["fuelType"].strip()
    electric = fuel_name.casefold() == "electricity"
    if electric:
        fuel = "ELECTRIC"
    elif row.get("atvType") == "Plug-in Hybrid":
        fuel = "PLUG_IN"
    elif row.get("atvType") == "Hybrid":
        fuel = "HYBRID"
    elif "diesel" in fuel_name.casefold():
        fuel = "DIESEL"
    elif fuel_name in {"Regular", "Premium", "Midgrade", "Gasoline", "Gasoline or E85"}:
        fuel = "PETROL"
    else:
        fuel = None
    engine = None
    if electric:
        engine = row.get("evMotor", "").strip() or "Electric motor"
    elif row["displ"] and row["cylinders"]:
        engine = f'{row["displ"]} L · {row["cylinders"]} cylinders'
        if row.get("tCharger") == "T":
            engine += " · turbocharged"
        if row.get("sCharger") == "S":
            engine += " · supercharged"
    specifications = {}
    if row["drive"].strip():
        specifications["Drive"] = row["drive"].strip()
    if fuel_name:
        specifications["EPA fuel designation"] = fuel_name
    if row.get("VClass", "").strip():
        specifications["EPA vehicle class"] = row["VClass"].strip()
    if row["comb08"].isdigit() and int(row["comb08"]) > 0:
        unit = "MPGe" if electric else "mpg (US)"
        specifications["EPA combined fuel economy"] = f'{row["comb08"]} {unit}'
    if fuel == "PLUG_IN" and row.get("combA08", "").isdigit() and int(row["combA08"]) > 0:
        specifications["EPA combined electric-mode economy"] = f'{row["combA08"]} MPGe'
    return {
        "make": row["make"], "model": name, "trim": trim,
        "year": year, "market": "US", "announced": False,
        "engine": engine, "fuel": fuel, "gearbox": row["trany"].strip() or None,
        "equipment": {}, "specifications": specifications,
        "sources": [{
            "title": SOURCE_TITLE, "url": f"https://www.fueleconomy.gov/feg/Find.do?action=sbs&id={row_id}",
            "scope": "U.S. ratings configuration. Retail trim equipment, generation and sales dates are not confirmed by this feed.",
        }],
        "verifiedOn": today,
    }


def identity(record):
    values = (record["market"], record["make"], record["model"], record["year"],
              record["trim"], record.get("engine"), record.get("gearbox"), record.get("fuel"),
              record["specifications"].get("Drive"))
    return json.dumps(values, ensure_ascii=False).casefold()


def differences(previous, current):
    changed = [label for field, label in FIELDS.items() if previous.get(field) != current.get(field)]
    for key in ("specifications", "equipment"):
        old, new = previous.get(key, {}), current.get(key, {})
        changed.extend(field for field in sorted(old.keys() | new.keys()) if old.get(field) != new.get(field))
    return changed


def changes_summary(previous, current, fields):
    values = {label: field for field, label in FIELDS.items()}

    def detail(record, label):
        if label in values:
            return record.get(values[label])
        return record.get("specifications", {}).get(label, record.get("equipment", {}).get(label))

    lines = []
    for field in fields:
        before, after = (detail(record, field) for record in (previous, current))
        if isinstance(before, (str, int)) or isinstance(after, (str, int)):
            lines.append(f"{field}: {before if before is not None else 'unknown'} → {after if after is not None else 'unknown'}")
        else:
            lines.append(f"{field} updated")
    return "; ".join(lines) + "."


def event(record, kind, summary, at, source_date=None, previous=None):
    event_id = hashlib.sha256(
        json.dumps([record["id"], kind, at, previous, summary], sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()[:24]
    return {
        "id": event_id, "versionId": record["id"], "kind": kind, "market": record["market"],
        "title": f'{record["year"]} {record["make"]} {record["model"]}',
        "summary": summary, "publishedAt": at, "sourceDate": source_date, "source": record["sources"][0],
    }


def apply_proposals(proposals, versions, news, review, at):
    accepted = {}
    for proposal in proposals:
        if proposal["decision"] == "pending":
            review.append(proposal)
            continue
        if proposal["decision"] == "rejected":
            continue
        if proposal["decision"] != "approved":
            raise ValueError("Unknown review decision")
        record = proposal["version"]
        validate_record(record)
        for row_id in proposal.get("epaIds", []):
            accepted[row_id] = record["id"]
        previous = versions.get(record["id"])
        if previous is None:
            kind = "Announcement" if record["announced"] else "Classic added" if record["year"] < int(at[:4]) - 20 else "New version"
            news.append(event(record, kind, proposal["summary"], at, proposal.get("sourceDate")))
        elif changed := differences(previous, record):
            news.append(event(record, "Specification change", changes_summary(previous, record, changed),
                              at, proposal.get("sourceDate"), previous))
        versions[record["id"]] = record
    return accepted


def agree(item_id, sourced_values, review, field, resolutions=(), credits=None):
    present = [(value, source) for value, source in sourced_values if value is not None]
    distinct = {json.dumps(value, sort_keys=True) for value, _ in present}
    if len(distinct) <= 1:
        return present[0][0] if present else None
    for resolution in resolutions:
        if (resolution["id"], resolution["field"]) != (item_id, field):
            continue
        expected = {json.dumps(value, sort_keys=True) for value in resolution["claims"]}
        choice = resolution["value"]
        if expected == distinct and (choice is None or json.dumps(choice, sort_keys=True) in distinct):
            source = resolution["source"]
            if not source["url"].startswith("https://"):
                raise ValueError("Review resolutions require an HTTPS source")
            if credits is not None:
                credits.append(source)
            return choice
    review.append({
        "id": item_id, "field": field,
        "claims": [{"value": value, "source": source} for value, source in present],
        "decision": "pending",
    })
    return None


def merge(candidates, item_id, review, curated=None, resolutions=()):
    # Identity fields with conflicting labels are held as a whole because a version cannot be identified safely.
    if len({(item["make"], item["model"], item["year"], item["market"]) for item in candidates}) > 1:
        agree(item_id, [(identity(item), item["sources"][0]) for item in candidates], review, "Vehicle identity")
        return None
    merged = dict(curated or candidates[0], id=item_id)
    all_records = candidates + ([curated] if curated else [])
    credits = []
    for field, label in FIELDS.items():
        compare = all_records
        if curated and field not in {"fuel", "engine", "gearbox", "body"}:
            continue
        if field in {"make", "model", "year", "announced", "note", "photo"}:
            continue
        value = agree(item_id, [(item.get(field), item["sources"][0]) for item in compare], review, label, resolutions, credits)
        if field == "trim" and value is None:
            return None
        if value is not None or field in merged:
            merged[field] = value
    fact_names = {field for item in all_records for field in item["specifications"]}
    merged["specifications"] = {}
    for field in sorted(fact_names):
        value = agree(item_id, [(item["specifications"].get(field), item["sources"][0]) for item in all_records], review, field, resolutions, credits)
        if value is not None:
            merged["specifications"][field] = value
    if curated:
        merged["sources"] = curated["sources"] + [s for s in candidates[0]["sources"] if s not in curated["sources"]]
    merged["sources"] = merged["sources"] + [source for source in credits if source not in merged["sources"]]
    return merged


def validate_record(record):
    if not re.fullmatch(r"[a-z0-9][a-z0-9/_-]{2,127}", record["id"]) or record["id"].startswith("demo/"):
        raise ValueError("Invalid public catalogue ID")
    if not 1900 <= record["year"] <= 2200 or not re.fullmatch(r"[A-Z]{2}", record["market"]):
        raise ValueError("Invalid market or year")
    if not all(record[key].strip() for key in ("make", "model", "trim", "verifiedOn")):
        raise ValueError("Incomplete vehicle")
    if not record["sources"] or any(not source["url"].startswith("https://") for source in record["sources"]):
        raise ValueError("Every version needs an HTTPS source")
    if any(value not in {"STANDARD", "EXTRA", "OPTION", "ABSENT", "UNKNOWN"} for value in record["equipment"].values()):
        raise ValueError("Unknown equipment fitment status")


def publish(previous, state, rows, proposals, checked_at, resolutions=()):
    if previous["schemaVersion"] != 1 or checked_at <= (previous.get("checkedAt") or ""):
        raise ValueError("Snapshot schema or check time is invalid")
    versions = {record["id"]: record for record in previous["versions"]}
    news = list(previous["news"])
    review = []
    # A review entry is processed only once. Its approved version becomes the
    # current editorial source for subsequent comparisons.
    decisions = dict(state.get("decisions", {}))
    new_proposals = []
    for proposal in proposals:
        if proposal["decision"] == "pending":
            new_proposals.append(proposal)
        elif decisions.get(proposal["id"]) != proposal:
            new_proposals.append(proposal)
            decisions[proposal["id"]] = proposal
    accepted = dict(state.get("editorialAliases", {}))
    accepted.update(apply_proposals(new_proposals, versions, news, review, checked_at))
    editorial = dict(state.get("editorial", {}))
    for proposal in new_proposals:
        if proposal["decision"] == "approved":
            record = proposal["version"]
            editorial[record["id"]] = record

    by_id, by_identity = {}, defaultdict(list)
    for row in sorted(rows, key=lambda x: int(x["id"])):
        record = facts(row, checked_at[:10])
        by_id.setdefault(row["id"], []).append((row, record))
        by_identity[identity(record)].append(row["id"])
    aliases = dict(state.get("aliases", {}))
    identities = dict(state.get("identities", {}))
    grouped = defaultdict(list)
    for row_id, sightings in by_id.items():
        key = identity(sightings[0][1])
        equivalents = by_identity[key]
        known = sorted({aliases[other] for other in equivalents if other in aliases})
        item_id = (accepted.get(row_id) or aliases.get(row_id) or
                   (known[0] if known else None) or identities.get(key) or f"epa/{min(equivalents, key=int)}")
        if len(known) > 1:
            agree(item_id, [(known_id, sightings[0][1]["sources"][0]) for known_id in known], review, "Potential duplicate")
        aliases[row_id] = item_id
        identities.setdefault(key, item_id)
        grouped[item_id] += sightings

    for item_id, sightings in grouped.items():
        old = versions.get(item_id)
        record = merge([item[1] for item in sightings], item_id, review, editorial.get(item_id), resolutions)
        if record is None:
            continue
        validate_record(record)
        row = sightings[0][0]
        if old is None:
            source_date = epa_date(row.get("createdOn"))
            detail = " · ".join(filter(None, (record["trim"], record.get("engine"), record.get("gearbox"),
                                               record["specifications"].get("Drive"))))
            news.append(event(record, "New version", f"{detail}. U.S. fuel-economy configuration added.",
                              checked_at, source_date))
        elif changed := differences(old, record):
            source_date = epa_date(row.get("modifiedOn"))
            news.append(event(record, "Specification change", changes_summary(old, record, changed),
                              checked_at, source_date, old))
        else:
            # Keep the original fact verification date and source anchor across identical imports.
            continue
        versions[item_id] = record

    values = list(versions.values())
    changed = values != previous["versions"] or news != previous["news"]
    snapshot = {**previous, "versions": values, "news": news, "checkedAt": checked_at,
                "revision": previous["revision"] + int(changed)}
    state = {"aliases": aliases, "identities": identities, "decisions": decisions,
             "editorialAliases": accepted, "editorial": editorial}
    return snapshot, state, review


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as file:
        json.dump(value, file, ensure_ascii=False, indent=2, sort_keys=True)
        file.write("\n")
    Path(file.name).replace(path)


def read_json(path, default=None):
    if default is not None and not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--source-archive", type=Path)
    args = parser.parse_args()
    public = args.root / "public" / "catalogue.json"
    state = args.root / "state.json"
    proposals = args.root / "proposals.json"
    resolutions = args.root / "resolutions.json"
    rows = load_rows(args.source_archive)
    checked_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    result, next_state, review = publish(read_json(public), read_json(state, {}),
                                         rows, read_json(proposals, []), checked_at, read_json(resolutions, []))
    if len(result["versions"]) < len(read_json(public)["versions"]):
        raise ValueError("Update would remove saved catalogue IDs")
    write_json(state, next_state)
    write_json(args.root / "review.json", review)
    write_json(public, result)
    print(f'{checked_at}: revision {result["revision"]}, {len(result["versions"])} versions, {len(review)} review items')


if __name__ == "__main__":
    main()
