"""Convert the documented Natural Earth source into compact, offline SVG paths."""

import argparse
import json
import math
from pathlib import Path

from shapely import make_valid
from shapely.geometry import shape
from shapely.ops import unary_union


REPUBLICS = set("ARM AZE BLR EST GEO KAZ KGZ LVA LTU MDA RUS TJK TKM UKR UZB".split())


def project(lon, lat):
    """Natural Earth projection, with Antarctica clipped from the displayed extent."""
    latitude = math.radians(lat)
    squared = latitude ** 2
    fourth = squared ** 2
    x = math.radians(lon) * (
        0.8707 - 0.131979 * squared + fourth * (
            -0.013791 + fourth * fourth * (0.003971 * squared - 0.001529 * fourth)
        )
    )
    y = latitude * (1.007226 + squared * (0.015085 + fourth * (
        -0.044475 + 0.028874 * squared - 0.005916 * fourth
    )))
    return round(500 + 175 * x, 1), round(257 - 177 * y, 1)


def svg_path(geometry):
    if geometry.geom_type == "Polygon":
        rings = [geometry.exterior, *geometry.interiors]
        return "".join(
            "M" + " ".join(
                f"{x:g},{y:g}" for x, y in (project(*p) for p in list(ring.coords)[:-1])
            ) + "Z"
            for ring in rings
        )
    if hasattr(geometry, "geoms"):
        return "".join(svg_path(part) for part in geometry.geoms)
    return ""


def main(source, output):
    neutral = []
    regions = {key: [] for key in ("US", "ENGLAND", "RU", "USSR", "CRIMEA")}
    for feature in json.loads(source.read_text(encoding="utf-8"))["features"]:
        properties = feature["properties"]
        subunit = properties["SU_A3"]
        country = "UKR" if subunit == "RUC" else properties["ADM0_A3"]
        if country == "ATA":
            continue
        geometry = make_valid(shape(feature["geometry"]))
        if country in REPUBLICS:
            regions["USSR"].append(geometry)
        if subunit == "RUC":
            regions["CRIMEA"].append(geometry)
        elif country == "USA":
            regions["US"].append(geometry)
        elif subunit == "ENG":
            regions["ENGLAND"].append(geometry)
        elif country == "RUS":
            regions["RU"].append(geometry)
        else:
            neutral.append({
                "historical": country in REPUBLICS,
                "path": svg_path(geometry.simplify(0.055)),
            })
    data = {
        "neutral": neutral,
        "regions": {
            key: svg_path(unary_union(parts).simplify(0.055)) for key, parts in regions.items()
        },
        "markers": {
            "US": project(-101, 40),
            "ENGLAND": project(-1.5, 53),
            "RU": project(94, 58),
        },
    }
    output.write_text(json.dumps(data, separators=(",", ":")) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    main(args.source, args.output)
