"""Small fictional parts catalog for local builds. No vendor data or benchmark scores."""
from app.domain.state_contracts import canonical_hash
from app.infrastructure.db.schema import SPEC_TABLES
from scripts.m7.seed import add, ident


def parts():
    """Yield category, demo model, label, package price in yuan, and typed specifications."""
    for model, socket, cores, watts, igpu, price in (
        ('D-C6', 'AM5', 6, 65, True, 999),
        ('D-C8', 'AM5', 8, 105, True, 1599),
        ('D-C12', 'LGA1700', 12, 125, False, 1899),
    ):
        yield 'CPU', model, f'{socket} {cores} 核处理器', price, dict(
            socket=socket, cores=cores, threads=cores * 2, tdp_w=watts, has_igpu=igpu,
            memory_types=['DDR5'], max_memory_gb=128, includes_cooler=False)
    for model, socket, chipset, form, slots, m2, price in (
        ('D-M2', 'AM5', 'A620', 'mATX', 2, 1, 599),
        ('D-M4', 'AM5', 'B650', 'ATX', 4, 3, 999),
        ('D-M5', 'LGA1700', 'B760', 'mATX', 4, 2, 869),
    ):
        yield 'Motherboard', model, f'{socket} {chipset} {form} 主板', price, dict(
            socket=socket, chipset=chipset, form_factor=form, ram_type='DDR5',
            ram_slots=slots, max_memory_gb=slots * 32, display_outputs=['HDMI'],
            m2_slots=[dict(id=f'M.2_{i+1}', protocols=['PCIe'], lengths_mm=[80]) for i in range(m2)])
    for vram, length, watts, pins, price in ((8, 214, 115, 1, 1799), (12, 280, 200, 1, 2799),
                                             (16, 335, 280, 2, 3599)):
        yield 'GPU', f'D-G{vram}', f'{vram}GB 独立显卡', price, dict(
            chipset=f'Demo G{vram}', vram_gb=vram, length_mm=length, tdp_w=watts,
            interface='PCIe', power_connectors={'pcie_8_pin': pins}, display_outputs=['HDMI', 'DP'])
    for gb, speed, price in ((16, 5200, 299), (32, 6000, 499), (64, 6400, 949)):
        yield 'RAM', f'D-R{gb}', f'DDR5 {gb}GB 双条套装', price, dict(
            ram_type='DDR5', total_capacity_gb=gb, module_capacity_gb=gb // 2,
            module_count=2, speed_mt_s=speed, form_factor='DIMM')
    for gb, generation, price in ((512, 3, 269), (1024, 4, 469), (2048, 4, 799)):
        yield 'Storage', f'D-S{gb}', f'NVMe SSD {gb}GB', price, dict(
            capacity_gb=gb, storage_type='SSD', form_factor='M.2', interface='PCIe',
            nvme=True, bus='PCIe', pcie_generation=generation, pcie_lanes=4, m2_length_mm=80)
    for watts, length, pins, price in ((550, 140, 1, 319), (750, 150, 2, 529), (850, 160, 3, 699)):
        yield 'PSU', f'D-P{watts}', f'ATX {watts}W 电源', price, dict(
            wattage_w=watts, form_factor='ATX', length_mm=length, connectors={'pcie_8_pin': pins})
    for gpu, cooler, forms, price in ((260, 145, ['mATX'], 219), (320, 160, ['mATX', 'ATX'], 349),
                                      (380, 180, ['mATX', 'ATX'], 499)):
        yield 'PCCase', f'D-K{gpu}', f'显卡限长 {gpu}mm 机箱', price, dict(
            supported_board_forms=forms, supported_psu_forms=['ATX'], max_gpu_length_mm=gpu,
            max_cooler_height_mm=cooler, max_psu_length_mm=180, psu_included=False)
    for height, fans, price in ((135, 1, 109), (155, 1, 159), (165, 2, 239)):
        yield 'CPUCooler', f'D-H{height}', f'{height}mm 风冷散热器', price, dict(
            sockets=['AM5', 'LGA1700'], height_mm=height, water_cooled=False, fan_quantity=fans)


async def load_catalog(c):
    """Insert all demo products into the caller's transaction, reusing the example illustration."""
    for category, model, title, yuan, specs in parts():
        pid = ident('demo:product:' + model)
        await add(c, 'products', id=pid, category=category, name=f'演示 {model} {title}', model=model,
                  default_price_minor=yuan * 100, default_price_kind='simulated_spec_price',
                  main_image_asset_id=ident('media'))
        await add(c, SPEC_TABLES[category].name, product_id=pid, **specs)
        await add(c, 'product_identifiers', id=ident('demo:mpn:' + model), product_id=pid,
                  scheme='mpn', value=model, source='demo')
        await add(c, 'product_price_estimates', id=ident('demo:price:' + model), product_id=pid,
                  estimate_kind='simulated_spec_price', amount_minor=yuan * 100, confidence='very_low',
                  method_version='demo-v1', input_fingerprint=canonical_hash([model, yuan, specs]),
                  evidence={'fixture': True, 'description': '演示价格，仅供本地体验'})
        await add(c, 'product_images', id=ident('demo:image:' + model), product_id=pid,
                  asset_id=ident('media'), role='main', sort_order=1, image_layer='category_generic',
                  source_metadata={'fixture': True, 'description': '演示示意图'})
