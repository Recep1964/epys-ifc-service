import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

import ifcopenshell
import ifcopenshell.util.element
import ifcopenshell.util.unit
from fastapi import FastAPI, File, Header, HTTPException, UploadFile
from fastapi.responses import JSONResponse

app = FastAPI(
    title="e-PYS IFC/BIM Kontrol Servisi",
    version="0.1.0",
    description="IFC dosyasını IfcOpenShell ile okuyup normalize JSON döndürür.",
)

API_KEY = os.getenv("API_KEY", "").strip()
MAX_FILE_MB = int(os.getenv("MAX_FILE_MB", "100"))
MAX_FILE_BYTES = MAX_FILE_MB * 1024 * 1024

ELEMENT_TYPES = [
    "IfcColumn", "IfcBeam", "IfcSlab", "IfcWall", "IfcWallStandardCase",
    "IfcDoor", "IfcWindow", "IfcStair", "IfcRoof", "IfcFooting",
    "IfcPile", "IfcMember", "IfcPlate", "IfcSpace",
]


def first_entity_name(model, ifc_type: str) -> str:
    items = model.by_type(ifc_type)
    if not items:
        return ""
    return str(getattr(items[0], "Name", "") or "")


def verify_api_key(value: Optional[str]) -> None:
    if not API_KEY:
        raise HTTPException(
            status_code=503,
            detail="Sunucu API_KEY environment variable ile yapılandırılmamış.",
        )
    if not value or value != API_KEY:
        raise HTTPException(status_code=401, detail="Geçersiz X-API-Key.")


def safe_float(value: Any) -> Optional[float]:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def extract_storeys(model, unit_scale: float) -> List[Dict[str, Any]]:
    storeys = model.by_type("IfcBuildingStorey")

    def sort_key(s):
        elev = safe_float(getattr(s, "Elevation", None))
        return (elev is None, elev if elev is not None else 0.0)

    result = []
    for s in sorted(storeys, key=sort_key):
        raw_elev = safe_float(getattr(s, "Elevation", None))
        result.append({
            "global_id": str(getattr(s, "GlobalId", "") or ""),
            "name": str(getattr(s, "Name", "") or ""),
            "long_name": str(getattr(s, "LongName", "") or ""),
            "elevation_m": round(raw_elev * unit_scale, 4)
            if raw_elev is not None else None,
        })
    return result


def extract_materials(model) -> List[str]:
    names = set()
    for material in model.by_type("IfcMaterial"):
        name = str(getattr(material, "Name", "") or "").strip()
        if name:
            names.add(name)
    return sorted(names)


def extract_element_counts(model) -> Dict[str, int]:
    counts = {}
    for ifc_type in ELEMENT_TYPES:
        try:
            counts[ifc_type] = len(model.by_type(ifc_type))
        except Exception:
            counts[ifc_type] = 0
    return counts


def get_qto_values(entity) -> Dict[str, Any]:
    try:
        return ifcopenshell.util.element.get_psets(entity, qtos_only=True) or {}
    except Exception:
        return {}


def find_quantity(qtos: Dict[str, Any], candidate_names: List[str]) -> Optional[float]:
    wanted = {n.lower() for n in candidate_names}
    for qto_data in qtos.values():
        if not isinstance(qto_data, dict):
            continue
        for key, value in qto_data.items():
            if key == "id":
                continue
            if str(key).lower() in wanted:
                number = safe_float(value)
                if number is not None:
                    return number
    return None


def extract_floor_areas(model, unit_scale: float):
    gross_total = 0.0
    net_total = 0.0
    gross_found = False
    net_found = False

    for storey in model.by_type("IfcBuildingStorey"):
        qtos = get_qto_values(storey)
        gross = find_quantity(qtos, ["GrossFloorArea", "GrossArea"])
        net = find_quantity(qtos, ["NetFloorArea", "NetArea"])

        if gross is not None:
            gross_total += gross * (unit_scale ** 2)
            gross_found = True
        if net is not None:
            net_total += net * (unit_scale ** 2)
            net_found = True

    return (
        round(gross_total, 3) if gross_found else None,
        round(net_total, 3) if net_found else None,
    )


def extract_quantity_summary(model, unit_scale: float) -> Dict[str, Any]:
    area_totals: Dict[str, float] = {}
    volume_totals: Dict[str, float] = {}

    try:
        for q in model.by_type("IfcQuantityArea"):
            name = str(getattr(q, "Name", "") or "UnnamedArea")
            value = safe_float(getattr(q, "AreaValue", None))
            if value is not None:
                area_totals[name] = area_totals.get(name, 0.0) + value * (unit_scale ** 2)
    except Exception:
        pass

    try:
        for q in model.by_type("IfcQuantityVolume"):
            name = str(getattr(q, "Name", "") or "UnnamedVolume")
            value = safe_float(getattr(q, "VolumeValue", None))
            if value is not None:
                volume_totals[name] = volume_totals.get(name, 0.0) + value * (unit_scale ** 3)
    except Exception:
        pass

    return {
        "areas_m2_by_quantity_name": {
            k: round(v, 3)
            for k, v in sorted(area_totals.items(), key=lambda x: x[0])[:50]
        },
        "volumes_m3_by_quantity_name": {
            k: round(v, 3)
            for k, v in sorted(volume_totals.items(), key=lambda x: x[0])[:50]
        },
    }


def build_checks(model, schema, project_name, building_name, storeys, element_counts, materials):
    checks = []

    def add(kontrol: str, sonuc: str, mesaj: str):
        checks.append({"kontrol": kontrol, "sonuc": sonuc, "mesaj": mesaj})

    add("IFC okunabilirlik", "PASS",
        "IFC dosyası IfcOpenShell tarafından başarıyla açıldı.")

    add("IFC schema", "PASS" if schema else "ERROR",
        f"IFC schema: {schema}" if schema else "IFC schema tespit edilemedi.")

    add("IfcProject", "PASS" if model.by_type("IfcProject") else "ERROR",
        f"Proje: {project_name}" if model.by_type("IfcProject") else "IfcProject bulunamadı.")

    add("IfcBuilding", "PASS" if model.by_type("IfcBuilding") else "ERROR",
        f"Bina: {building_name}" if model.by_type("IfcBuilding") else "IfcBuilding bulunamadı.")

    add("Kat bilgisi", "PASS" if storeys else "ERROR",
        f"{len(storeys)} adet IfcBuildingStorey bulundu."
        if storeys else "IfcBuildingStorey bulunamadı.")

    total_elements = len(model.by_type("IfcElement"))
    add("Yapı elemanları", "PASS" if total_elements > 0 else "ERROR",
        f"Toplam IfcElement sayısı: {total_elements}"
        if total_elements > 0 else "Modelde IfcElement bulunamadı.")

    core_count = (
        element_counts.get("IfcColumn", 0)
        + element_counts.get("IfcBeam", 0)
        + element_counts.get("IfcSlab", 0)
        + element_counts.get("IfcWall", 0)
    )
    add("Temel yapı elemanları", "PASS" if core_count > 0 else "WARNING",
        f"Kolon+kiriş+döşeme+duvar toplamı: {core_count}"
        if core_count > 0 else "Kolon/kiriş/döşeme/duvar bulunamadı.")

    add("Malzeme bilgisi", "PASS" if materials else "WARNING",
        f"{len(materials)} malzeme tanımı bulundu."
        if materials else "IfcMaterial tanımı bulunamadı.")

    names = [str(s.get("name") or "").strip() for s in storeys]
    blank_names = sum(1 for n in names if not n)
    add("Kat isimleri", "PASS" if blank_names == 0 else "WARNING",
        "Tüm katların adı mevcut."
        if blank_names == 0 else f"{blank_names} katın adı boş.")

    nonblank_lower = [n.lower() for n in names if n]
    duplicate_count = len(nonblank_lower) - len(set(nonblank_lower))
    add("Tekrarlanan kat isimleri", "PASS" if duplicate_count == 0 else "WARNING",
        "Tekrarlanan kat adı yok."
        if duplicate_count == 0 else f"{duplicate_count} tekrarlanan kat adı tespit edildi.")

    return checks


@app.get("/")
def root():
    return {
        "status": "ok",
        "service": "IFC_BIM_CONTROL",
        "message": "e-PYS IFC/BIM Kontrol Servisi",
    }


@app.get("/health")
def health():
    return {
        "status": "ok",
        "service": "IFC_BIM_CONTROL",
        "ifcopenshell_version": getattr(ifcopenshell, "version", "unknown"),
        "api_key_configured": bool(API_KEY),
        "max_file_mb": MAX_FILE_MB,
    }


@app.post("/analyze")
async def analyze(
    file: UploadFile = File(...),
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
):
    verify_api_key(x_api_key)

    filename = file.filename or "model.ifc"
    if not filename.lower().endswith(".ifc"):
        raise HTTPException(status_code=400, detail="Yalnız .ifc dosyası kabul edilir.")

    tmp_path: Optional[str] = None

    try:
        suffix = Path(filename).suffix or ".ifc"
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp_path = tmp.name
            total = 0

            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break

                total += len(chunk)
                if total > MAX_FILE_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=f"Dosya çok büyük. Maksimum {MAX_FILE_MB} MB.",
                    )
                tmp.write(chunk)

        if total == 0:
            raise HTTPException(status_code=400, detail="Yüklenen IFC dosyası boş.")

        with open(tmp_path, "rb") as f:
            header = f.read(512).upper()

        if b"ISO-10303-21" not in header and b"FILE_SCHEMA" not in header:
            raise HTTPException(
                status_code=400,
                detail="Dosya IFC-SPF biçiminde görünmüyor. IFCZIP bu MVP sürümünde desteklenmiyor.",
            )

        try:
            model = ifcopenshell.open(tmp_path)
        except Exception as exc:
            return JSONResponse(
                status_code=422,
                content={
                    "service_name": "IFC_BIM_CONTROL",
                    "service_status": "FAILED",
                    "filename": filename,
                    "checks": [],
                    "warnings": [],
                    "errors": [{
                        "kontrol": "IFC okunabilirlik",
                        "sonuc": "ERROR",
                        "mesaj": f"IFC dosyası açılamadı: {type(exc).__name__}: {exc}",
                    }],
                    "data": {},
                },
            )

        schema = str(getattr(model, "schema", "") or "")
        project_name = first_entity_name(model, "IfcProject")
        site_name = first_entity_name(model, "IfcSite")
        building_name = first_entity_name(model, "IfcBuilding")

        try:
            unit_scale = float(ifcopenshell.util.unit.calculate_unit_scale(model))
        except Exception:
            unit_scale = 1.0

        storeys = extract_storeys(model, unit_scale)
        element_counts = extract_element_counts(model)
        materials = extract_materials(model)
        gross_floor_area_m2, net_floor_area_m2 = extract_floor_areas(model, unit_scale)
        quantity_summary = extract_quantity_summary(model, unit_scale)

        elevations = [
            s["elevation_m"] for s in storeys
            if s.get("elevation_m") is not None
        ]
        building_height = (
            round(max(elevations) - min(elevations), 3)
            if len(elevations) >= 2 else None
        )

        checks = build_checks(
            model, schema, project_name, building_name,
            storeys, element_counts, materials
        )
        errors = [c for c in checks if c["sonuc"] == "ERROR"]
        warnings = [c for c in checks if c["sonuc"] == "WARNING"]
        service_status = "FAILED" if errors else "COMPLETED"

        data = {
            "filename": filename,
            "ifc_schema": schema,
            "project_name": project_name,
            "site_name": site_name,
            "building_name": building_name,
            "storey_count": len(storeys),
            "storeys": storeys,
            "element_counts": element_counts,
            "materials": materials,
            "gross_floor_area_m2": gross_floor_area_m2,
            "net_floor_area_m2": net_floor_area_m2,
            "quantity_summary": quantity_summary,
            "bounding_box": None,
            "building_height": building_height,
            "model_dimensions": None,
            "total_ifc_elements": len(model.by_type("IfcElement")),
            "file_size_mb": round(total / (1024 * 1024), 3),
            "unit_scale_to_m": unit_scale,
        }

        return {
            "service_name": "IFC_BIM_CONTROL",
            "service_status": service_status,
            **data,
            "checks": checks,
            "warnings": warnings,
            "errors": errors,
            "data": data,
        }

    except HTTPException:
        raise
    except Exception as exc:
        return JSONResponse(
            status_code=500,
            content={
                "service_name": "IFC_BIM_CONTROL",
                "service_status": "FAILED",
                "filename": file.filename or "",
                "checks": [],
                "warnings": [],
                "errors": [{
                    "kontrol": "Sunucu",
                    "sonuc": "ERROR",
                    "mesaj": f"Beklenmeyen hata: {type(exc).__name__}: {exc}",
                }],
                "data": {},
            },
        )
    finally:
        try:
            await file.close()
        except Exception:
            pass

        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
