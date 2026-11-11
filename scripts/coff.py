"""Read native i386 COFF objects and VC4.2 linker MAP files, without modifying them.

parse_object(path) returns a symbol-name -> definition dictionary. Offsets are
section-relative. ``raw`` is hex-encoded original object data; relocation offsets
are relative to that definition. Aux-derived extents are certain; fallback
extents are explicitly uncertain and stop at the next definition/section end.
Undefined externals, absolute symbols and COFF bookkeeping symbols are excluded.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
import re
import struct


class CoffError(ValueError):
    pass


def _slice(data: bytes, offset: int, size: int, description: str) -> bytes:
    if offset < 0 or size < 0 or offset + size > len(data):
        raise CoffError(f"truncated {description}")
    return data[offset : offset + size]


def review_content_digest(path: str | Path) -> str:
    """Compare complete COFF content except its build timestamp, never EXE scores.

    Full object hashes still seal native provenance. This additional review key
    includes every section, relocation, symbol and trailing byte without
    relying on potentially truncated public-symbol extents.
    """
    data = Path(path).read_bytes()
    header = _slice(data, 0, 20, "COFF header")
    machine, _, _, _, _, optional_size, _ = struct.unpack("<HHIIIHH", header)
    if machine != 0x14C or optional_size:
        raise CoffError("expected a native i386 COFF object, not an image/archive")
    return hashlib.sha256(data[:4] + data[8:]).hexdigest()


def parse_object(path: str | Path) -> dict[str, dict]:
    data = Path(path).read_bytes()
    header = _slice(data, 0, 20, "COFF header")
    machine, section_count, _, symbol_offset, symbol_count, optional_size, _ = (
        struct.unpack("<HHIIIHH", header)
    )
    if machine != 0x14C or optional_size:
        raise CoffError("expected a native i386 COFF object, not an image/archive")
    _slice(data, 20, section_count * 40, "section table")
    if not symbol_offset:
        if symbol_count:
            raise CoffError("symbol count without a symbol table")
        return {}
    _slice(data, symbol_offset, symbol_count * 18, "symbol table")
    string_offset = symbol_offset + symbol_count * 18
    string_size = struct.unpack("<I", _slice(data, string_offset, 4, "string table"))[0]
    if string_size < 4:
        raise CoffError("invalid COFF string table length")
    strings = _slice(data, string_offset, string_size, "string table")

    def long_name(offset: int) -> str:
        if offset < 4 or offset >= len(strings):
            raise CoffError("invalid COFF long-name offset")
        end = strings.find(b"\0", offset)
        if end < 0:
            raise CoffError("unterminated COFF long name")
        return strings[offset:end].decode("cp1252")

    sections = []
    for index in range(section_count):
        record = data[20 + index * 40 : 60 + index * 40]
        name_bytes = record[:8].split(b"\0", 1)[0]
        if name_bytes.startswith(b"/") and name_bytes[1:].isdigit():
            name = long_name(int(name_bytes[1:]))
        else:
            name = name_bytes.decode("cp1252")
        _, _, raw_size, raw_offset, relocation_offset, _, relocation_count, _, flags = (
            struct.unpack("<IIIIIIHHI", record[8:])
        )
        if flags & 0x01000000:
            raise CoffError("extended relocation counts are unsupported")
        raw = _slice(data, raw_offset, raw_size, "section data") if raw_offset else b""
        _slice(data, relocation_offset, relocation_count * 10, "relocations")
        sections.append(
            {
                "name": name,
                "raw": raw,
                "relocation_offset": relocation_offset,
                "relocation_count": relocation_count,
                "flags": flags,
            }
        )

    symbols = {}
    index = 0
    while index < symbol_count:
        record = data[symbol_offset + index * 18 : symbol_offset + (index + 1) * 18]
        if record[:4] == b"\0\0\0\0":
            name = long_name(struct.unpack("<I", record[4:8])[0])
        else:
            name = record[:8].split(b"\0", 1)[0].decode("cp1252")
        value, section, symbol_type, storage, auxiliary_count = struct.unpack(
            "<IhHBB", record[8:]
        )
        if index + auxiliary_count >= symbol_count:
            raise CoffError("auxiliary symbols run past the symbol table")
        auxiliary = data[
            symbol_offset + (index + 1) * 18 :
            symbol_offset + (index + 1 + auxiliary_count) * 18
        ]
        symbols[index] = {
            "name": name,
            "value": value,
            "section": section,
            "type": symbol_type,
            "storage": storage,
            "auxiliary": auxiliary,
        }
        index += auxiliary_count + 1

    definitions = []
    for symbol in symbols.values():
        section_index = symbol["section"]
        if not (1 <= section_index <= section_count):
            continue
        section = sections[section_index - 1]
        # STATIC section definitions and .bf/.ef records are not function bodies.
        if symbol["storage"] not in (2, 3) or (
            symbol["storage"] == 3
            and symbol["type"] == 0
            and symbol["name"] == section["name"]
        ):
            continue
        if symbol["value"] > len(section["raw"]):
            if section["flags"] & 0x80:  # Uninitialized data has no object bytes.
                continue
            raise CoffError(f"symbol outside its section: {symbol['name']}")
        definitions.append(symbol)

    result = {}
    relocation_types = {0x0006: "DIR32", 0x0007: "DIR32NB", 0x0014: "REL32"}
    for symbol in definitions:
        section = sections[symbol["section"] - 1]
        start = symbol["value"]
        size = 0
        if symbol["type"] & 0x30 == 0x20 and symbol["auxiliary"]:
            size = struct.unpack("<I", symbol["auxiliary"][4:8])[0]
        extent = "function_aux" if size else "next_definition_or_section_end"
        if not size:
            end = min(
                (
                    other["value"]
                    for other in definitions
                    if other["section"] == symbol["section"] and other["value"] > start
                ),
                default=len(section["raw"]),
            )
            size = end - start
        if start + size > len(section["raw"]):
            raise CoffError(f"function extent outside its section: {symbol['name']}")
        relocations = []
        for index in range(section["relocation_count"]):
            offset = section["relocation_offset"] + index * 10
            address, target_index, relocation_type = struct.unpack(
                "<IIH", data[offset : offset + 10]
            )
            if address >= len(section["raw"]):
                raise CoffError("relocation outside its section")
            if target_index not in symbols:
                raise CoffError("relocation references a missing/auxiliary symbol")
            if start <= address < start + size:
                relocations.append(
                    {
                        "offset": address - start,
                        "type": relocation_type,
                        "type_name": relocation_types.get(relocation_type, "UNKNOWN"),
                        "symbol": symbols[target_index]["name"],
                    }
                )
        raw = section["raw"][start : start + size]
        definition = {
            "section": section["name"],
            "section_index": symbol["section"],
            "offset": start,
            "size": size,
            "extent": extent,
            "uncertain": extent != "function_aux",
            "raw": raw.hex(),
            "raw_sha256": hashlib.sha256(raw).hexdigest(),
            "relocations": relocations,
        }
        if symbol["name"] in result:
            raise CoffError(f"ambiguous duplicate definition: {symbol['name']}")
        result[symbol["name"]] = definition
    return result


_MAP_SYMBOL = re.compile(
    r"^\s*[0-9A-Fa-f]{4}:[0-9A-Fa-f]{8}\s+"
    r"(?P<symbol>\S+)\s+(?P<va>[0-9A-Fa-f]{8,16})\s+(?P<tail>.+?)\s*$"
)


def parse_map(path: str | Path) -> dict[str, dict]:
    """Preserve exact Lib:Object owners; omit nonunique file-local static names."""
    result = {}
    static_symbols = {}
    ambiguous_statics = set()
    in_statics = False
    for line in Path(path).read_text(encoding="cp1252").splitlines():
        if line.strip() == "Static symbols":
            in_statics = True
            continue
        match = _MAP_SYMBOL.match(line)
        if not match:
            continue
        owner = re.sub(r"^(?:[fi]\s+)+", "", match["tail"]).strip()
        definition = {"va": int(match["va"], 16), "object": owner}
        if in_statics:
            name = match["symbol"]
            if name in ambiguous_statics:
                continue
            previous = static_symbols.get(name)
            if previous is not None and previous != definition:
                del static_symbols[name]
                ambiguous_statics.add(name)
            else:
                static_symbols[name] = definition
            continue
        previous = result.get(match["symbol"])
        if previous is not None and previous != definition:
            raise CoffError(f"ambiguous MAP symbol: {match['symbol']}")
        result[match["symbol"]] = definition
    for name, definition in static_symbols.items():
        if name not in result:
            result[name] = definition
    return result
