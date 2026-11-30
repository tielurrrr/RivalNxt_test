from __future__ import annotations

import re
from pathlib import Path
from typing import Optional, Tuple

__all__ = ["parse_mod_filename", "parse_mod_filename_to_row", "nexus_filename_candidates"]


# A single version segment as Nexus writes it into filenames ("1", "0b", "v2", "12").
# Four-digit-plus numbers are rejected: those are almost always part of the mod
# NAME (skin names like "2099", years) rather than a version component.
_VERSION_SEGMENT = re.compile(r"^[vV]?\d{1,3}[a-zA-Z]?$")
_TIMESTAMP_TAIL = re.compile(r"^(.*?)-(\d{9,11})(?:[\s\-_]+(?:\(\d+\)|\d+))?$")


def nexus_filename_candidates(filename: str) -> list[Tuple[str, int, str]]:
    """Return every plausible (name, mod_id, version) split of a dash-style
    Nexus filename (<name>-<mod_id>-<version>-<timestamp>), best guess first.

    Names often contain "-<digits>-" themselves ("Emma-2099-Cleavage-738-1-...").
    The old single regex took the FIRST number after the name, so that file was
    read as mod 2099 (an unrelated mod) instead of 738. Here splits whose version
    is made only of short numeric segments are preferred, and callers that can
    reach the Nexus API should verify the candidates in order.
    """
    if not filename:
        return []
    base = Path(filename).stem
    m = _TIMESTAMP_TAIL.match(base)
    if not m:
        return []
    head = m.group(1)
    tokens = head.split("-")
    good: list[Tuple[str, int, str]] = []
    weak: list[Tuple[str, int, str]] = []
    # mod_id token index i must leave >=1 name token before it and >=1 version token after it
    for i in range(1, len(tokens) - 1):
        tok = tokens[i]
        if not re.fullmatch(r"\d{1,7}", tok):
            continue
        name_raw = "-".join(tokens[:i])
        version_tokens = tokens[i + 1:]
        if not name_raw.strip() or not all(version_tokens):
            continue
        name = re.sub(r"\s+", " ", name_raw.replace("_", " ").strip())
        cand = (name, int(tok), ".".join(version_tokens))
        if all(_VERSION_SEGMENT.match(v) for v in version_tokens):
            good.append(cand)
        else:
            weak.append(cand)
    # Among "good" splits the leftmost keeps the longest version, which matches
    # Nexus' habit of writing "1.0.2" as "1-0-2".
    return good + weak


def parse_mod_filename(filename: str) -> Tuple[str, Optional[int], str]:
    """Extract name, mod_id, and version from a mod filename.
    
    Prioritizes the official Nexus Mods naming convention:
    <name>-<mod_id>-<version>-<timestamp>.<ext>

    Also handles the space-separated NMM/browser style:
    <name words> <mod_id> <version tokens> <timestamp> [optional extra]
    e.g. "Azure Shade Up 4985 1 0 1763999096 8"
    """
    if not filename:
        return "", None, ""
        
    p = Path(filename)
    base = p.stem

    # 0. Dash-style Nexus names: pick the most plausible split (see
    #    nexus_filename_candidates for why the plain regex below gets it wrong).
    candidates = nexus_filename_candidates(filename)
    if candidates:
        return candidates[0]

    # 1. Check for official Nexus naming convention (dash-separated)
    # Pattern: <Name>-<ModID>-<Version>-<Timestamp>[optional suffix]
    #
    # The key to parsing this correctly is anchoring on the TIMESTAMP, which is
    # always a 9-11 digit Unix epoch value (e.g. 1776061797).
    # We then parse BACKWARDS from the timestamp to find:
    #   - timestamp  : 9-11 digits at the end
    #   - version    : 1 or more digit segments (e.g. "1-1", "4-5")
    #   - mod_id     : 1-7 digits (Nexus mod IDs are currently 1-6 digits)
    #   - name       : everything before the mod_id
    #
    # Using a non-greedy name group (.+?) and anchoring the timestamp size
    # prevents the regex from greedily consuming numbers that are part of the mod_id.
    nexus_pattern = re.compile(
        r"^(.+?)"           # Name (non-greedy)
        r"-(\d{1,7})"       # -ModID (1-7 digits, currently Nexus IDs are 1-6 digits)
        r"-([\w][\w\.-]*\w|[\w])"  # -Version (alphanumeric led, alphanumeric, dots, and dashes)
        r"-(\d{9,11})"      # -Timestamp (9-11 digit Unix epoch)
        r"(?:[\s\-_]+(?:\(\d+\)|\d+))?"   # Optional browser duplicate suffix like " (1)", "-1", "_1"
        r"$"
    )
    nexus_match = nexus_pattern.match(base)
    
    if nexus_match:
        name_raw = nexus_match.group(1)
        mod_id = int(nexus_match.group(2))
        version = nexus_match.group(3).replace("-", ".")
        # Clean up name: normalize underscores but preserve intentional dashes-as-spaces
        name = name_raw.replace("_", " ").strip()
        name = re.sub(r"\s+", " ", name)
        return name, mod_id, version

    # 1b. Space-separated Nexus convention (NMM / browser download-manager style).
    #     Format: <Name words> <ModID> <version tokens> <Timestamp> [optional extra number]
    #     Examples:
    #       "Azure Shade Up 4985 1 0 1763999096 8"
    #       "Thicc Scarlet Witch 5704 1 3 1774422798 1"
    #       "Chaos Radiance User Interface Overhaul 4804 4 5 1762687295 5"
    #
    # Strategy: anchor on the timestamp (9-11 digit epoch), then read backwards:
    #   - optional trailing extra number after timestamp
    #   - version segments (one or more space-separated digit groups before timestamp)
    #   - ModID (single 1-7 digit number just before version)
    #   - name = everything before the ModID
    #
    # We use a non-greedy version group so the ModID is correctly separated.
    nexus_space_pattern = re.compile(
        r"^(.+?)"                   # Name (non-greedy)
        r"\s+(\d{1,7})"             # space + ModID (1-7 digits)
        r"\s+([\w\.]+(?:\s+[\w\.]+)*?)"  # space + Version tokens (non-greedy, 1+ alphanumeric groups)
        r"\s+(\d{9,11})"            # space + Timestamp (9-11 digit epoch)
        r"(?:\s+\d+)?"              # optional trailing extra number (e.g. "8", "5", "1")
        r"$"
    )
    nexus_space_match = nexus_space_pattern.match(base)

    if nexus_space_match:
        name_raw = nexus_space_match.group(1)
        mod_id_candidate = int(nexus_space_match.group(2))
        version_raw = nexus_space_match.group(3)

        # Sanity check: the "name" part must contain at least one non-digit character
        # to avoid misidentifying a pure-numeric string as a name.
        if re.search(r"[^\d\s]", name_raw):
            version = version_raw.replace(" ", ".")
            name = name_raw.replace("_", " ").strip()
            name = re.sub(r"\s+", " ", name)
            return name, mod_id_candidate, version

    # 2. Heuristic parsing for non-Nexus files
    # Strip Unreal Engine .pak suffixes like _9999999_P, _P, _p
    base = re.sub(r"_(?:\d+_)?(?:P|p)$", "", base)

    # Fallback: Search for version patterns like v1.2.3 or 1.2.3
    # We do this BEFORE the general token split to avoid taking a version-like number as a Mod ID
    version_match = re.search(r"(?:[vV]\s?|[-_ ])(\d+\.\d+(?:\.\d+)*)", base)
    if not version_match:
        version_match = re.search(r"(\d+\.\d+(?:\.\d+)*)", base)

    version = ""
    if version_match:
        version = version_match.group(1)

    # For non-official files, we are much stricter about what looks like a Mod ID.
    # We only take it if it's explicitly labeled or if it's a large number 
    # separated by a dash at the end of the name part.
    
    # Try to find an explicit Mod ID like "ModID_12345"
    explicit_match = re.search(r"ModID[_-]?(\d+)", base, re.I)
    if explicit_match:
        mod_id = int(explicit_match.group(1))
        name = base[:explicit_match.start()].replace("_", " ").replace("-", " ").strip("-_ ")
        name = re.sub(r"\s+", " ", name) or base
        return name, mod_id, version

    # If no official pattern and no explicit ID, we treat the whole thing as the name
    # unless it matches a very specific "Name-12345" where 12345 is at the end.
    # This avoids "Luna-Mirae-2099" being parsed as Mod #2099.
    
    final_name = base.replace("_", " ").replace("-", " ").strip()
    final_name = re.sub(r"\s+", " ", final_name)
    return final_name, None, version





def parse_mod_filename_to_row(filename: str) -> tuple[str, str, str]:
	"""Compatibility helper returning ``(name, mod_id_string, version)``."""
	name, mod_id_val, version = parse_mod_filename(filename)
	return name, str(mod_id_val) if mod_id_val is not None else "", version
