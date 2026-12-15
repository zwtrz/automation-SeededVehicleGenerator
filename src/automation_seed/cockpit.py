"""Playable V3 cockpit props for Automation's centimetre Z-up bodymesh."""

import json
import math
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from .camera_postprocess import (
    inspect_exported_camera_and_props,
    automation_cm_to_beamng_m,
)


def split_wheel(dae, placement):
    """Move complete connected wheel surfaces out of body0 in fixture coordinates."""
    x, y, z = placement["position"]
    angle = math.radians(-placement["rotation"][0])
    c, s = math.cos(angle), math.sin(angle)
    radius = (placement["bbox_max"][0] - placement["bbox_min"][0]) / 2
    body, rest = dae.split("</geometry>", 1)
    if "_body0-POSITION" not in body or 'meter = "0.010000"' not in body:
        raise ValueError("Unsupported Automation body mesh")
    coords = iter(
        map(float, body.split("<float_array")[1].split(">")[1].split("<")[0].split())
    )
    points = [
        (a + x, (b - y) * s + (d - z) * c, -(b - y) * c + (d - z) * s)
        for a, b, d in zip(coords, coords, coords, strict=True)
    ]
    parent = list(range(len(points)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    blocks = []
    for m in re.finditer(r"<triangles .*?</triangles>", body, re.S):
        xml = m[0]
        stride = xml.count("<input ")
        indices = list(map(int, xml.split("<p>")[1].split("</p>")[0].split()))
        verts = iter(indices[::stride])
        for i, j, k in zip(verts, verts, verts, strict=True):
            r = root(i)
            parent[root(j)] = parent[root(k)] = r
        blocks.append((m, stride, indices))
    excluded = {
        root(i)
        for i, (u, v, w) in enumerate(points)
        if math.hypot(u, v) > radius + 0.6 or w < -0.15 or w > 16
    }
    wheel = []
    for m, stride, indices in reversed(blocks):
        keep = []
        for i in range(0, len(indices), 3 * stride):
            tri = indices[i : i + 3 * stride]
            if root(tri[0]) in excluded:
                keep.extend(tri)
            else:
                wheel.extend(points[k] for k in tri[::stride])
        if len(keep) != len(indices):
            xml = re.sub('count="[0-9]+"', f'count="{len(keep) // (3 * stride)}"', m[0])
            xml = (
                xml.split("<p>")[0]
                + "<p>"
                + " ".join(map(str, keep))
                + "</p></triangles>"
            )
            body = body[: m.start()] + (xml if keep else "") + body[m.end() :]
    if len(wheel) < 600 or any(
        max(sign * p[i] for p in wheel) < radius * 0.78
        for sign in (-1, 1)
        for i in (0, 1)
    ):
        raise ValueError("Cannot isolate steering rim on this body")
    return body + "</geometry>" + rest, [tuple(t / 100 for t in p) for p in wheel]


def add_mesh(dae, name, material, vertices):
    xyz = " ".join(f"{100 * t:.6g}" for point in vertices for t in point)
    n = len(vertices)
    indices = " ".join(map(str, range(n)))
    geo = f"""<geometry id="{name}-lib" name="{name}Mesh"><mesh>
    <source id="{name}-p"><float_array id="{name}-a" count="{3 * n}">{xyz}</float_array>
    <technique_common><accessor source="#{name}-a" count="{n}" stride="3">
    <param name="X" type="float"/><param name="Y" type="float"/><param name="Z" type="float"/>
    </accessor></technique_common></source>
    <vertices id="{name}-v"><input semantic="POSITION" source="#{name}-p"/></vertices>
    <triangles count="{n // 3}" material="{material}"><input semantic="VERTEX" offset="0" source="#{name}-v"/>
    <p>{indices}</p></triangles></mesh></geometry>"""
    node = f"""<node name="{name}" id="{name}" sid="{name}">
    <matrix sid="matrix">1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1</matrix>
    <instance_geometry url="#{name}-lib"><bind_material><technique_common>
    <instance_material symbol="{material}" target="#{material}"/>
    </technique_common></bind_material></instance_geometry></node>"""
    return dae.replace("</library_geometries>", geo + "</library_geometries>").replace(
        "</visual_scene>", node + "</visual_scene>"
    )


def process(source: Path, dest: Path, fixtures: dict, *, ev_plan=None):
    info = inspect_exported_camera_and_props(source)
    interior = fixtures["interior"]
    if not interior.get("supported"):
        raise ValueError("A supported cabin with interior generation enabled is required.")
    if not info.body0_pos_m or not info.dash_cam_m:
        raise ValueError("Missing cockpit camera or body offset.")
    wheel = next(p for p in interior["placements"] if p["role"] == "steering_wheel")
    style = fixtures["style"]["family"]
    variant = interior.get("wheel_variant", 0)
    with zipfile.ZipFile(source) as zin:
        main = info.main_jbeam_member
        folder = main.rsplit("/", 1)[0]
        (mesh,) = [
            n
            for n in zin.namelist()
            if n.startswith(folder + "/") and n.endswith("_bodymesh.dae")
        ]
        prefix = "ase3_" + folder.split("/")[1] + "_"
        jb = zin.read(main).decode()
        if prefix in jb or info.steering_prop_meshes or jb.count('"props":') != 1:
            raise ValueError("Existing cockpit props or unsupported JBeam")
        # Exporter cabin rectangle. Local X runs right, Y rearward.
        # BeamNG derives Z as Y cross X. Reject other layouts.
        nodes = {}
        for key in ("a49", "a50", "a45"):
            (row,) = re.findall(r'\["' + key + r'",\s*([-.0-9eE+, ]+),\s*\{', jb)
            nodes[key] = tuple(map(float, row.split(",")))
        a, b, d = nodes.values()
        if not (b[0] < a[0] and d[1] > a[1] and b[1:] == a[1:] and d[::2] == a[::2]):
            raise ValueError("Unsupported cockpit node axes")
        dae, vertices = split_wheel(zin.read(mesh).decode(), wheel)
        props = []
        materials = {}

        def prop(part, verts, pos, tilt, color, func="steering", rate=0, limit=1000):
            nonlocal dae
            name = prefix + part
            mat = name + "_mat"
            stage = {"baseColorFactor": [*color, 1], "roughnessFactor": 0.6}
            if "marks" in part or "needle" in part:
                stage["emissiveFactor"] = [v * 2 for v in color]
            materials[mat] = {
                "name": mat,
                "mapTo": mat,
                "class": "Material",
                "version": 1.5,
                "doubleSided": True,
                "Stages": [stage, {}, {}, {}],
            }
            dae = dae.replace(
                "</library_materials>",
                f'<material id="{mat}" name="{mat}"><instance_effect url="#{mat}-fx"/></material></library_materials>',
            )
            dae = dae.replace(
                "</library_effects>",
                f'<effect id="{mat}-fx"><profile_COMMON><technique sid="standard"/></profile_COMMON></effect></library_effects>',
            )
            dae = add_mesh(dae, name, mat, verts)
            props.append(
                [
                    func,
                    name,
                    *nodes,
                    dict(x=-tilt, y=0, z=0),
                    dict(x=0, y=0, z=rate),
                    dict(x=0, y=0, z=0),
                    -limit if func == "steering" else 0,
                    limit,
                    0,
                    1,
                    {
                        "translationUseMeters": True,
                        "baseTranslation": dict(
                            x=a[0] - pos[0], y=pos[1] - a[1], z=pos[2] - a[2]
                        ),
                    },
                ]
            )

        pos = automation_cm_to_beamng_m(wheel["position"], info.body0_pos_m)
        tilt = -wheel["rotation"][0]
        prop(
            "wheel",
            vertices,
            pos,
            tilt,
            [0.10, 0.055, 0.024]
            if style in ("classic", "luxury")
            else [0.045, 0.045, 0.05],
            rate=1,
        )
        from .dial import dial

        dual = style in ("sport", "street_tuner", "rally", "luxury")
        # Native electricMotor shift logic publishes the absolute motor RPM.
        # Six major divisions give whole thousands on either scale.
        rpm_scale = 18000 if ev_plan and ev_plan["max_rpm"] > 12000 else 12000
        for tach in range(1 + dual):
            key = "tach_" if tach else "speed_"
            scale = 0.86 if dual else 1.05
            center = (
                pos[0] + ((0.063 if tach else -0.063) if dual else 0),
                pos[1] - 0.055,
                pos[2] + 0.095,
            )
            for layer, points in dial(style, variant, bool(tach), rpm_scale=rpm_scale).items():
                moving = layer == "needle"
                rate = (-240 / rpm_scale if tach else -3.6) if moving else 0
                color = (
                    ([1, 0.09, 0.01] if variant % 2 else [1, 0.34, 0.015])
                    if moving
                    else ([0.9, 0.94, 1] if layer == "marks" else [0.012, 0.014, 0.02])
                )
                prop(
                    key + layer,
                    [tuple(x * scale for x in p) for p in points],
                    center,
                    14,
                    color,
                    "rpm" if tach else "wheelspeed",
                    rate,
                    rpm_scale if tach else 240 / 3.6,
                )
        header = jb.index("],", jb.index('"props":')) + 2
        jb = (
            jb[:header]
            + "\n"
            + "".join(json.dumps(row, allow_nan=False) + ",\n" for row in props)
            + jb[header:]
        )
        ET.fromstring(dae)
        with zipfile.ZipFile(dest, "x") as out:
            for entry in zin.infolist():
                data = (
                    jb.encode()
                    if entry.filename == main
                    else dae.encode()
                    if entry.filename == mesh
                    else zin.read(entry)
                )
                out.writestr(entry, data, compresslevel=1)
            out.writestr(
                zipfile.ZipInfo(folder + "/" + prefix + "cockpit.materials.json"),
                json.dumps(materials),
            )
    return {"version": 1, "wheel": wheel["asset_name"], "props": [p[1] for p in props]}
