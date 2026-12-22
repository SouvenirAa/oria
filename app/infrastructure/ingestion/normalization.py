"""OpenDB 九类硬件的确定性映射，缺值保留为空并逐字段说明原因。"""

from copy import deepcopy
from functools import lru_cache
import json
import math
from pathlib import Path
import re

from jsonschema import Draft7Validator


MAPPING_VERSION = "opendb-d2-v1"
PROJECT_ROOT = Path(__file__).resolve().parents[3]
BASIC_FIELDS = {
    "CPU": ("socket", "cores", "threads", "tdp_w"),
    "Motherboard": ("socket", "form_factor", "chipset", "ram_type", "max_memory_gb", "ram_slots"),
    "GPU": ("chipset", "vram_gb", "tdp_w", "length_mm"),
    "RAM": ("ram_type", "form_factor", "total_capacity_gb", "speed_mt_s", "module_count", "module_capacity_gb"),
    "Storage": ("capacity_gb", "storage_type", "interface", "form_factor"),
    "PSU": ("wattage_w", "form_factor"),
    "CPUCooler": ("sockets", "water_cooled"),
    "PCCase": ("form_factor", "supported_board_forms"),
    "CaseFan": ("size_mm", "pack_count", "connector", "pwm"),
}
MISSING = object()


@lru_cache(maxsize=9)
def _local_schema(category):
    manifest = json.loads((PROJECT_ROOT / "data/manifests/opendb-snapshot.json").read_text(encoding="utf-8"))
    return json.loads((PROJECT_ROOT / manifest["snapshot_path"] / "schemas" / f"{category}.schema.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=18)
def _validator(schema_json):
    schema = json.loads(schema_json)
    Draft7Validator.check_schema(schema)
    return Draft7Validator(schema)


def _get(raw, path):
    current = raw
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return MISSING
        current = current[part]
    return current


class _Reader:
    def __init__(self, raw, issues):
        self.raw = raw
        self.issues = issues

    def issue(self, field, path, code, message, severity="warning", value=MISSING):
        if value is MISSING:
            value = _get(self.raw, path)
        self.issues.append({
            "field": field, "canonical_field": field, "source_field": path,
            "code": code, "severity": severity, "message": message,
            "raw_value": None if value is MISSING else deepcopy(value),
        })

    def value(self, field, path):
        value = _get(self.raw, path)
        if value is MISSING:
            self.issue(field, path, "missing", "来源未提供该字段")
            return None
        if value is None:
            self.issue(field, path, "null", "来源字段为空")
        return value

    def text(self, field, path, *, none_is_unknown=True):
        value = self.value(field, path)
        if value is None:
            return None
        if not isinstance(value, str):
            self.issue(field, path, "invalid_type", "应为字符串，规范字段保留为空")
            return None
        value = value.strip()
        if not value or (none_is_unknown and value.lower() in ("none", "null", "n/a", "unknown")):
            self.issue(field, path, "empty", "来源为空字符串或未知占位值")
            return None
        return value

    def number(self, field, path, *, integer=False, allow_zero=False, maximum=None):
        value = self.value(field, path)
        if value is None:
            return None
        if type(value) not in (int, float) or not math.isfinite(value):
            self.issue(field, path, "invalid_type", "应为有限数值，不从字符串或布尔值猜测转换")
            return None
        if value < 0 or (value == 0 and not allow_zero):
            self.issue(field, path, "nonpositive" if not allow_zero else "negative", "无效数值或零占位值，规范字段保留为空")
            return None
        if integer and (value != int(value) or value > 2_147_483_647):
            self.issue(field, path, "invalid_integer", "应为数据库可容纳的整数，禁止截断小数")
            return None
        if maximum is not None and value > maximum:
            self.issue(field, path, "out_of_range", "超出规范字段范围，原值保留在原始记录")
            return None
        return int(value) if integer else value

    def boolean(self, field, path):
        value = self.value(field, path)
        if value is not None and type(value) is not bool:
            self.issue(field, path, "invalid_type", "应为布尔值，规范字段保留为空")
            return None
        return value

    def strings(self, field, path, *, empty_is_unknown=True):
        value = self.value(field, path)
        if value is None:
            return None
        if not isinstance(value, list):
            self.issue(field, path, "invalid_type", "应为字符串数组，规范字段保留为空")
            return None
        if any(not isinstance(item, str) or not item.strip() for item in value):
            self.issue(field, path, "invalid_items", "数组包含无效元素，等待核实后补齐")
            return None
        if not value and empty_is_unknown:
            self.issue(field, path, "empty", "来源空数组未提供有效支持列表")
            return None
        return list(dict.fromkeys(item.strip() for item in value))

    def container(self, field, path, kind):
        value = self.value(field, path)
        if value is None:
            return None
        if not isinstance(value, kind):
            self.issue(field, path, "invalid_type", f"应为 {'JSON 对象' if kind is dict else 'JSON 数组'}")
            return None
        self.nested_nulls(field, path, value)
        return deepcopy(value)

    def nested_nulls(self, field, path, value):
        """规范 JSON 容器存在不等于其子字段已知；保留原值并逐路径留证。"""
        entries = value.items() if isinstance(value, dict) else enumerate(value)
        for key, item in entries:
            child_field, child_path = f"{field}.{key}", f"{path}.{key}"
            if item is None:
                self.issue(child_field, child_path, "null", "来源 JSON 容器的该子字段为空", value=None)
            elif isinstance(item, (dict, list)):
                self.nested_nulls(child_field, child_path, item)

    def count_object(self, field, path):
        value = self.container(field, path, dict)
        if value is None:
            return None
        for key, count in value.items():
            if count is not None and (type(count) not in (int, float) or not math.isfinite(count) or count < 0 or count != int(count)):
                self.issue(f"{field}.{key}", f"{path}.{key}", "invalid_count", "接口数量必须为非负整数，零表示明确不存在")
                value[key] = None
        return value

    def not_applicable(self, field, path, message):
        self.issue(field, path, "not_applicable", message, severity="info")


def _cpu(reader):
    spec = {
        "socket": reader.text("socket", "socket"),
        "cores": reader.number("cores", "cores.total", integer=True),
        "threads": reader.number("threads", "cores.threads", integer=True),
        "memory_types": reader.strings("memory_types", "specifications.memory.types"),
        "max_memory_gb": reader.number("max_memory_gb", "specifications.memory.maxSupport"),
        "memory_channels": reader.number("memory_channels", "specifications.memory.channels", integer=True),
        "tdp_w": reader.number("tdp_w", "specifications.tdp"),
        "raw_ppt_w": reader.number("raw_ppt_w", "specifications.ppt", allow_zero=True),
        "includes_cooler": reader.boolean("includes_cooler", "specifications.includesCooler"),
        "packaging": reader.text("packaging", "specifications.packaging"),
    }
    path = "specifications.integratedGraphics.model"
    model = _get(reader.raw, path)
    if isinstance(model, str) and model.strip().lower() == "none":
        spec.update(has_igpu=False, igpu_model=None)
        reader.not_applicable("igpu_model", path, "来源明确声明无核显，不需要核显型号")
    else:
        spec["igpu_model"] = reader.text("igpu_model", path)
        spec["has_igpu"] = True if spec["igpu_model"] else None
        if spec["has_igpu"] is None:
            reader.issue("has_igpu", path, "unknown", "未提供有效核显型号，不能推断有或无核显")
    return spec


def _motherboard(reader):
    return {
        "socket": reader.text("socket", "socket"),
        "chipset": reader.text("chipset", "chipset"),
        "form_factor": reader.text("form_factor", "form_factor"),
        "ram_type": reader.text("ram_type", "memory.ram_type"),
        "ram_slots": reader.number("ram_slots", "memory.slots", integer=True),
        "max_memory_gb": reader.number("max_memory_gb", "memory.max"),
        "wireless_networking": reader.text("wireless_networking", "wireless_networking", none_is_unknown=False),
        "pcie_slots": reader.container("pcie_slots", "pcie_slots", list),
        "m2_slots": reader.container("m2_slots", "m2_slots", list),
        "storage_ports": reader.count_object("storage_ports", "storage_devices"),
        "display_outputs": reader.container("display_outputs", "display_outputs", list),
        "back_connect": reader.boolean("back_connect", "back_connect_connectors"),
    }


def _gpu(reader):
    spec = {
        "chipset": reader.text("chipset", "chipset"),
        "vram_gb": reader.number("vram_gb", "memory"),
        "memory_type": reader.text("memory_type", "memory_type"),
        "interface": reader.text("interface", "interface"),
        "tdp_w": reader.number("tdp_w", "tdp"),
        "length_mm": reader.number("length_mm", "length"),
        "slot_width": reader.number("slot_width", "total_slot_width", maximum=99999.999),
        "power_connectors": reader.count_object("power_connectors", "power_connectors"),
    }
    if _get(reader.raw, "display_outputs") is not MISSING and _get(reader.raw, "display_outputs") is not None:
        spec["display_outputs"] = reader.container("display_outputs", "display_outputs", list)
    else:
        outputs = reader.count_object("display_outputs", "video_outputs")
        spec["display_outputs"] = None if outputs is None else [
            {"connector": "displayport" if key.startswith("displayport") else "hdmi" if key.startswith("hdmi") else key,
             "version_label": key, "count": count}
            for key, count in outputs.items() if count is not None and count > 0
        ]
    return spec


def _ram(reader):
    spec = {
        "ram_type": reader.text("ram_type", "ram_type"),
        "form_factor": reader.text("form_factor", "form_factor"),
        "total_capacity_gb": reader.number("total_capacity_gb", "capacity"),
        "module_capacity_gb": reader.number("module_capacity_gb", "modules.capacity_gb"),
        "module_count": reader.number("module_count", "modules.quantity", integer=True),
        "speed_mt_s": reader.number("speed_mt_s", "speed", integer=True),
        "cas_latency": reader.number("cas_latency", "cas_latency", maximum=99999.999),
        "voltage_v": reader.number("voltage_v", "voltage", maximum=9999.9999),
        "height_mm": reader.number("height_mm", "height"),
        "ecc": reader.text("ecc", "ecc"),
        "registered": reader.text("registered", "registered"),
        "profiles": reader.strings("profiles", "profile_support", empty_is_unknown=False),
    }
    total, module, count = (spec[k] for k in ("total_capacity_gb", "module_capacity_gb", "module_count"))
    if total is not None and module is not None and count is not None and total != module * count:
        for field, path in (("total_capacity_gb", "capacity"), ("module_capacity_gb", "modules.capacity_gb"), ("module_count", "modules.quantity")):
            reader.issue(field, path, "inconsistent_kit", "总容量与单条容量×条数矛盾，三项规范字段留空等待核实", severity="error")
            spec[field] = None
    return spec


def _storage(reader):
    spec = {
        "capacity_gb": reader.number("capacity_gb", "capacity"),
        "storage_type": reader.text("storage_type", "storage_type"),
        "form_factor": reader.text("form_factor", "form_factor"),
        "interface": reader.text("interface", "interface"),
        "nvme": reader.boolean("nvme", "nvme"),
        "bus": None, "pcie_generation": None, "pcie_lanes": None, "m2_length_mm": None,
    }
    interface = spec["interface"] or ""
    if "PCIe" in interface:
        spec["bus"] = "PCIe"
        generation = re.search(r"PCIe\s+(\d+(?:\.\d+)?)", interface)
        lanes = re.search(r"\bx(\d+)\b", interface)
        spec["pcie_generation"] = float(generation[1]) if generation else None
        spec["pcie_lanes"] = int(lanes[1]) if lanes else None
        if not generation:
            reader.issue("pcie_generation", "interface", "not_provided", "接口明确为 PCIe，但未给出代际")
        if not lanes:
            reader.issue("pcie_lanes", "interface", "not_provided", "接口明确为 PCIe，但未给出通道数")
    else:
        for bus in ("SAS", "SATA", "PATA"):
            if bus in interface:
                spec["bus"] = bus
                break
        if spec["bus"] is None:
            reader.issue("bus", "interface", "unknown", "接口信息不足以确认总线；不由 M.2 或 U.2 形态猜测协议")
        for field in ("pcie_generation", "pcie_lanes"):
            if spec["bus"]:
                reader.not_applicable(field, "interface", "明确为非 PCIe 总线")
            else:
                reader.issue(field, "interface", "unknown", "总线未确认，不能推断 PCIe 参数")
    form = spec["form_factor"] or ""
    length = re.fullmatch(r"M\.2-(\d{2})(\d{2,3})", form)
    if length:
        spec["m2_length_mm"] = int(length[2])
    elif form and not form.startswith("M.2"):
        reader.not_applicable("m2_length_mm", "form_factor", "该产品不是 M.2 形态")
    else:
        reader.issue("m2_length_mm", "form_factor", "unknown", "未提供可解析的 M.2 长度")
    # 已明确的非 PCIe 协议与 NVMe=true 矛盾，不选择性相信某一来源字段。
    if spec["bus"] in ("SATA", "SAS", "PATA") and spec["nvme"] is True:
        reader.issue("nvme", "nvme", "protocol_conflict", "非 PCIe 总线与 NVMe=true 矛盾，规范 NVMe 标记留空", severity="error")
        spec["nvme"] = None
    return spec


def _psu(reader):
    return {
        "wattage_w": reader.number("wattage_w", "wattage", integer=True),
        "form_factor": reader.text("form_factor", "form_factor"),
        "length_mm": reader.number("length_mm", "length"),
        "efficiency_rating": reader.text("efficiency_rating", "efficiency_rating"),
        "modular": reader.text("modular", "modular"),
        "connectors": reader.count_object("connectors", "connectors"),
    }


def _cooler(reader):
    spec = {
        "sockets": reader.strings("sockets", "cpu_sockets"),
        "water_cooled": reader.boolean("water_cooled", "water_cooled"),
        "height_mm": reader.number("height_mm", "height"),
        "fan_size_mm": reader.number("fan_size_mm", "fan_size", integer=True),
        "fan_quantity": reader.number("fan_quantity", "fan_quantity", integer=True, allow_zero=True),
    }
    if spec["water_cooled"] is False and _get(reader.raw, "radiator_size") in (MISSING, None, 0):
        spec["radiator_size_mm"] = None
        reader.not_applicable("radiator_size_mm", "radiator_size", "明确为风冷，不需要冷排尺寸")
    else:
        spec["radiator_size_mm"] = reader.number("radiator_size_mm", "radiator_size", integer=True)
    return spec


def _case(reader):
    return {
        "form_factor": reader.text("form_factor", "form_factor"),
        "supported_board_forms": reader.strings("supported_board_forms", "supported_motherboard_form_factors"),
        "supported_psu_forms": reader.strings("supported_psu_forms", "supported_power_supply_form_factors"),
        "max_gpu_length_mm": reader.number("max_gpu_length_mm", "max_video_card_length"),
        "max_cooler_height_mm": reader.number("max_cooler_height_mm", "max_cpu_cooler_height"),
        "max_psu_length_mm": reader.number("max_psu_length_mm", "max_psu_length"),
        "psu_included": reader.boolean("psu_included", "power_supply_included"),
        "special_notes": reader.text("special_notes", "special_notes"),
        "supports_back_connect": reader.boolean("supports_back_connect", "supports_rear_connecting_motherboard"),
    }


def _fan(reader):
    return {
        "size_mm": reader.number("size_mm", "size", integer=True),
        "pack_count": reader.number("pack_count", "quantity", integer=True),
        "pwm": reader.boolean("pwm", "pwm"),
        "connector": reader.text("connector", "connector"),
        "lighting": reader.strings("lighting", "lighting", empty_is_unknown=False),
        "flow_direction": reader.text("flow_direction", "flow_direction"),
        "is_oem": reader.boolean("is_oem", "isOEM"),
    }


MAPPERS = {"CPU": _cpu, "Motherboard": _motherboard, "GPU": _gpu, "RAM": _ram,
           "Storage": _storage, "PSU": _psu, "CPUCooler": _cooler, "PCCase": _case, "CaseFan": _fan}


def _identifiers(reader):
    values = set()
    opendb_id = _get(reader.raw, "opendb_id")
    if not isinstance(opendb_id, str) or not opendb_id.strip():
        reader.issue("identifiers.opendb", "opendb_id", "missing_identity", "缺少稳定 OpenDB 标识，导入器需要使用来源路径追溯", severity="error")
    canonical = _get(reader.raw, "identifiers.identifiers")
    if isinstance(canonical, list):
        for index, item in enumerate(canonical):
            if not isinstance(item, dict):
                continue
            scheme, value, region = (item.get(k) for k in ("type", "value", "region"))
            if scheme in ("mpn", "upc", "ean", "gtin") and isinstance(value, str) and value.strip() and isinstance(region, str) and region.strip():
                values.add((scheme, value.strip(), region.strip()))
            else:
                reader.issue("identifiers", f"identifiers.identifiers.{index}", "invalid_identifier", "标识类型、值或地区无效，未写入规范标识表", severity="error", value=item)
    parts = _get(reader.raw, "metadata.part_numbers")
    if isinstance(parts, list):
        values.update(("mpn", part.strip(), "all") for part in parts if isinstance(part, str) and part.strip())
    return [{"scheme": scheme, "value": value, "region": region, "source": "opendb"} for scheme, value, region in sorted(values)]


def normalize_record(category, raw, *, schema=None):
    """返回可写入 D1 表的事实；schema 错误不等于丢弃或隔离记录。"""
    if category not in MAPPERS:
        raise ValueError(f"不支持的主机配件类别：{category}")
    schema = schema if schema is not None else _local_schema(category)
    issues = []
    validator = _validator(json.dumps(schema, sort_keys=True))
    errors = sorted(validator.iter_errors(raw), key=lambda error: str(list(error.absolute_path)))
    for error in errors:
        path = ".".join(str(part) for part in error.absolute_path) or "$"
        issues.append({"field": path, "canonical_field": None, "source_field": path,
                       "code": f"schema_{error.validator}", "severity": "error",
                       "message": error.message, "raw_value": deepcopy(error.instance)})
    result = {"product": None, "spec": None, "manufacturer_name": None,
              "chipset_manufacturer_name": None, "identifiers": [], "issues": issues,
              "basic_ready": False, "schema_valid": not errors, "quarantined": False}
    if not isinstance(raw, dict):
        result["quarantined"] = True
        issues.append({"field": "$", "canonical_field": None, "source_field": "$",
                       "code": "invalid_record", "severity": "error", "message": "顶层不是产品对象，隔离保留原始数据", "raw_value": deepcopy(raw)})
        return result
    reader = _Reader(raw, issues)
    name = reader.text("product.name", "metadata.name")
    if name is None:
        result["quarantined"] = True
        reader.issue("product.name", "metadata.name", "missing_identity", "没有有效产品名称，保留原始记录等待核实", severity="error")
        return result
    explicit_category = raw.get("category")
    wattage = raw.get("wattage")
    valid_wattage = type(wattage) in (int, float) and math.isfinite(wattage) and wattage > 0
    capacity = raw.get("capacity")
    storage_structure = raw.get("storage_type") in ("SSD", "HDD", "SSHD") and (
        (type(capacity) in (int, float) and math.isfinite(capacity) and capacity > 0)
        or (isinstance(raw.get("interface"), str) and bool(raw["interface"].strip()))
    )
    psu_form = raw.get("form_factor") in ("ATX", "SFX", "SFX-L", "TFX", "Flex ATX", "Mini-ITX", "ATX/EPS")
    storage_title = bool(re.search(r"\b(?:SSD|HDD|SSHD|NVMe|Solid State Drive|Hard Drive)\b", name, re.I))
    misplaced_psu = category == "PSU" and not valid_wattage and (storage_structure or (storage_title and not psu_form))
    if (explicit_category in MAPPERS and explicit_category != category) or misplaced_psu:
        result["quarantined"] = True
        reader.issue("product.category", "metadata.name" if misplaced_psu else "category", "category_mismatch", "来源目录与产品类别明显不符；保留原始记录，不自动改类", severity="error")
        result["identifiers"] = _identifiers(reader)
        return result
    result["product"] = {"category": category, "name": name,
                         "model": reader.text("product.model", "metadata.model"),
                         "series": reader.text("product.series", "metadata.series"),
                         "variant": reader.text("product.variant", "metadata.variant"),
                         "status": "catalogued", "spec_revision": 1}
    result["manufacturer_name"] = reader.text("manufacturer_name", "metadata.manufacturer")
    if category == "GPU":
        result["chipset_manufacturer_name"] = reader.text("chipset_manufacturer_name", "chipset_manufacturer")
    result["identifiers"] = _identifiers(reader)
    spec = MAPPERS[category](reader)
    extra = {key: deepcopy(value) for key, value in raw.items() if key not in ("opendb_id", "metadata", "identifiers")}
    # 规范列只提取业务所需字段，来源规格及元数据长尾均可追溯，不覆盖 raw。
    metadata = raw.get("metadata")
    if isinstance(metadata, dict):
        extra["source_metadata"] = {key: deepcopy(value) for key, value in metadata.items()
                                    if key not in ("name", "manufacturer", "model", "series", "variant", "part_numbers")}
    spec["extra_specs"] = extra
    result["spec"] = spec
    required = BASIC_FIELDS[category]
    if category == "CPUCooler":
        required += ("radiator_size_mm",) if spec["water_cooled"] is True else ("height_mm",)
    result["basic_ready"] = all(spec.get(field) is not None and spec.get(field) != [] for field in required)
    return result
