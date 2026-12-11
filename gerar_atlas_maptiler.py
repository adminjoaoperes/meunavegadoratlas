import csv
import gzip
import io
import json
import math
import re
import unicodedata
import urllib.parse
import urllib.request
import zipfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed

import mapbox_vector_tile

MAPTILER_STYLE_URL = "https://api.maptiler.com/maps/01a236a5-c330-7750-ac7a-b7880efc4bfc/style.json?key=ioli7P5LedAxlBu2ayny"

NE_PLACES_10M_URL = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_populated_places.geojson"
NE_ADMIN1_10M_URL = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_admin_1_states_provinces.geojson"
NE_ADMIN0_10M_URL = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_admin_0_countries.geojson"

GEONAMES_CITIES500_URL = "https://download.geonames.org/export/dump/cities500.zip"
GEONAMES_ADMIN1_URL = "https://download.geonames.org/export/dump/admin1CodesASCII.txt"
GEONAMES_ADMIN2_URL = "https://download.geonames.org/export/dump/admin2Codes.txt"

ARQUIVO_CAPITAIS_SAIDA = "capitais.geojson"
ARQUIVO_INTRUSOS_SAIDA = "rotulos_intrusos.json"


def normalizar(texto):
    if not texto:
        return ""
    s = unicodedata.normalize("NFKD", str(texto)).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"\s*\([^)]*\)", "", s).strip()
    s = re.sub(
        r"^(?:Wilaya|Provincia|Província|Province|Estado|Região|Región|Region|Région|Prefecture|"
        r"Oblast|Distrito|Département|Departamento|Department|Governorate|County|Condado|"
        r"Arrondissement|Município|Municipio|Voivodeship|Krai|Okrug|Canton|Cantão|"
        r"Delegation\s+of|Délégation\s+de)\s+(?:de\s+la|de\s+las|de\s+los|de|del|do|da|dos|das|des|du|of|d')?\s*",
        "",
        s,
        flags=re.IGNORECASE,
    ).strip()
    s = re.sub(
        r"\s+(?:Department|Département|Departamento|Province|Provincia|Província|Region|Região|"
        r"Región|Région|State|Estado|District|Distrito|Prefecture|Governorate|County|Oblast|"
        r"Municipality|Município|Municipio)$",
        "",
        s,
        flags=re.IGNORECASE,
    ).strip()
    s = re.sub(r"\b(?:y|e|and|et)\b", " ", s, flags=re.IGNORECASE)
    return re.sub(r"[^a-z0-9]", "", s.lower()).replace("k", "c").replace("y", "i")


def normalizar_estrito(texto):
    if not texto:
        return ""
    s = unicodedata.normalize("NFKD", str(texto)).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"\s*\([^)]*\)", "", s).strip()
    return re.sub(r"[^a-z0-9]", "", s.lower()).replace("k", "c").replace("y", "i")


def distancia_km(lat1, lng1, lat2, lng2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def baixar_bytes(url, timeout=60):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "AtlasMundialSeculoXXI/44.0 (https://minjoaoperes.github.io)"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        return gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw


def baixar_json(url, timeout=60):
    return json.loads(baixar_bytes(url, timeout=timeout).decode("utf-8"))


def baixar_texto(url, timeout=60):
    return baixar_bytes(url, timeout=timeout).decode("utf-8", errors="replace")


def carregar_geonames_completo():
    print("Baixando hierarquia administrativa completa do GeoNames (admin1, admin2 e cities500)...", flush=True)
    nomes_admin1 = {}
    nomes_norm_adm1_por_iso = defaultdict(set)
    for linha in baixar_texto(GEONAMES_ADMIN1_URL).splitlines():
        partes = linha.split("\t")
        if len(partes) >= 2:
            cod = partes[0].strip()
            nome = partes[1].strip()
            nomes_admin1[cod] = nome
            iso = cod.split(".", 1)[0].upper()
            if normalizar(nome):
                nomes_norm_adm1_por_iso[iso].add(normalizar(nome))
            if len(partes) >= 3 and normalizar(partes[2]):
                nomes_norm_adm1_por_iso[iso].add(normalizar(partes[2]))

    nomes_admin2 = {}
    nomes_norm_adm2_por_iso = defaultdict(set)
    for linha in baixar_texto(GEONAMES_ADMIN2_URL).splitlines():
        partes = linha.split("\t")
        if len(partes) >= 2:
            cod = partes[0].strip()
            nome = partes[1].strip()
            nomes_admin2[cod] = nome
            iso = cod.split(".", 1)[0].upper()
            if normalizar(nome):
                nomes_norm_adm2_por_iso[iso].add(normalizar(nome))
            if len(partes) >= 3 and normalizar(partes[2]):
                nomes_norm_adm2_por_iso[iso].add(normalizar(partes[2]))

    zip_raw = baixar_bytes(GEONAMES_CITIES500_URL, timeout=90)
    sedes_gn = []
    with zipfile.ZipFile(io.BytesIO(zip_raw)) as zf:
        txt_nome = next(n for n in zf.namelist() if n.endswith(".txt"))
        with zf.open(txt_nome) as f_txt:
            leitor = csv.reader(io.TextIOWrapper(f_txt, encoding="utf-8", errors="replace"), delimiter="\t")
            for row in leitor:
                if len(row) < 15:
                    continue
                fcode = row[7].strip()
                if fcode not in ("PPLC", "PPLA", "PPLA2", "PPLA3"):
                    continue
                try:
                    lat = round(float(row[4]), 5)
                    lng = round(float(row[5]), 5)
                    pop = int(row[14] or 0)
                except Exception:
                    continue
                iso = row[8].strip().upper()
                adm1 = row[10].strip()
                adm2 = row[11].strip()
                adm3 = row[12].strip()
                nome_cidade = row[1].strip()
                cod1 = f"{iso}.{adm1}"
                cod2 = f"{iso}.{adm1}.{adm2}"
                sedes_gn.append({
                    "nome": nome_cidade,
                    "fcode": fcode,
                    "iso": iso,
                    "adm1": adm1,
                    "adm2": adm2,
                    "adm3": adm3,
                    "cod1": cod1,
                    "cod2": cod2,
                    "regiao_adm1": nomes_admin1.get(cod1, ""),
                    "regiao_adm2": nomes_admin2.get(cod2, ""),
                    "lat": lat,
                    "lng": lng,
                    "pop": pop,
                })

    print(f"GeoNames carregado: {len(sedes_gn)} sedes administrativas (PPLC/PPLA/PPLA2/PPLA3).", flush=True)
    return sedes_gn, nomes_admin1, nomes_admin2, nomes_norm_adm1_por_iso, nomes_norm_adm2_por_iso


def extrair_rotulos_maptiler_z4_z6(style_url):
    """
    Lê apenas os rótulos de zoom 4 e 6 do MapTiler v4 (rápido, ~2s) para detectar
    rótulos que vazaram para o nível errado (ex.: Delegations da Tunísia no admin_level 40).
    """
    print("Inspecionando rótulos de nível estadual/regional no MapTiler v4...", flush=True)
    estilo = baixar_json(style_url, timeout=20)
    parsed = urllib.parse.urlparse(style_url)
    api_key = urllib.parse.parse_qs(parsed.query).get("key", [""])[0]

    template = None
    for src_nome, src_def in estilo.get("sources", {}).items():
        if src_def.get("type") != "vector":
            continue
        if "tiles" in src_def:
            template = src_def["tiles"][0]
            if src_nome == "v4":
                break
        elif "url" in src_def:
            tj_url = src_def["url"]
            if api_key and "key=" not in tj_url:
                tj_url += ("&" if "?" in tj_url else "?") + f"key={api_key}"
            try:
                tj = baixar_json(tj_url, timeout=15)
                if tj.get("tiles"):
                    template = tj["tiles"][0]
                    if src_nome == "v4":
                        break
            except Exception:
                pass

    if not template:
        return []

    rotulos = []
    vistos = set()

    def baixar_tile(args):
        z, x, y = args
        url_t = template.replace("{z}", str(z)).replace("{x}", str(x)).replace("{y}", str(y))
        try:
            raw = baixar_bytes(url_t, timeout=6)
            return z, x, y, mapbox_vector_tile.decode(raw) if raw else None
        except Exception:
            return z, x, y, None

    tiles = [(z, x, y) for z in (4, 6) for x in range(2 ** z) for y in range(2 ** z)]
    with ThreadPoolExecutor(max_workers=48) as pool:
        for fut in as_completed([pool.submit(baixar_tile, t) for t in tiles]):
            z, x, y, dec = fut.result()
            if not dec or "state_label" not in dec:
                continue
            ldata = dec["state_label"]
            extent = float(ldata.get("extent", 4096))
            n = 2.0 ** z
            for feat in ldata.get("features", []):
                geom = feat.get("geometry", {})
                if geom.get("type") != "Point":
                    continue
                props = feat.get("properties", {})
                adm_raw = props.get("admin_level")
                try:
                    adm_lvl = int(adm_raw) * 10 if int(adm_raw) < 10 else int(adm_raw)
                except Exception:
                    continue
                nome_pt = str(props.get("name:pt") or props.get("name_pt") or props.get("name") or "").strip()
                nome_orig = str(props.get("name") or "").strip()
                nome_en = str(props.get("name:en") or "").strip()
                if not nome_pt:
                    continue
                px, py = geom["coordinates"][0], geom["coordinates"][1]
                lng = round(((x + px / extent) / n) * 360.0 - 180.0, 4)
                lat = round(math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * ((y + 1.0 - py / extent) / n))))), 4)
                chave = (adm_lvl, normalizar_estrito(nome_pt), round(lat, 1), round(lng, 1))
                if chave in vistos:
                    continue
                vistos.add(chave)
                iso = str(props.get("iso_a2") or props.get("country") or "").upper().strip()
                rotulos.append({
                    "adm_level": adm_lvl,
                    "iso": iso,
                    "variantes": {v for v in (nome_pt, nome_orig, nome_en) if v},
                    "lat": lat,
                    "lng": lng,
                })
    return rotulos


def executar():
    print("Baixando bases Natural Earth 10m (Admin 0, Admin 1 e Populated Places)...", flush=True)
    ne_admin0 = baixar_json(NE_ADMIN0_10M_URL)
    ne_admin1 = baixar_json(NE_ADMIN1_10M_URL)
    ne_places = baixar_json(NE_PLACES_10M_URL)
    (
        sedes_gn,
        nomes_admin1_gn,
        nomes_admin2_gn,
        nomes_norm_adm1_por_iso,
        nomes_norm_adm2_por_iso,
    ) = carregar_geonames_completo()

    pais_pt_por_iso = {}
    pais_pt_por_adm0 = {}
    for feat in ne_admin0.get("features", []):
        props = feat.get("properties", {})
        nome_pt = str(props.get("NAME_PT") or props.get("NAME") or props.get("ADMIN") or "").strip()
        iso = str(props.get("ISO_A2") or props.get("ISO_A2_EH") or "").upper().strip()
        adm0_a3 = str(props.get("ADM0_A3") or "").upper().strip()
        if iso and iso != "-99" and nome_pt:
            pais_pt_por_iso[iso] = nome_pt
        if adm0_a3 and nome_pt:
            pais_pt_por_adm0[adm0_a3] = nome_pt

    admin1_pt_por_chave = {}
    for feat in ne_admin1.get("features", []):
        props = feat.get("properties", {})
        iso = str(props.get("iso_a2") or "").upper().strip()
        nome_en = str(props.get("name") or "").strip()
        nome_pt = str(props.get("name_pt") or nome_en).strip()
        if iso and iso != "-99":
            if nome_en:
                admin1_pt_por_chave[(iso, normalizar(nome_en))] = nome_pt
                nomes_norm_adm1_por_iso[iso].add(normalizar(nome_en))
            if nome_pt:
                admin1_pt_por_chave[(iso, normalizar(nome_pt))] = nome_pt
                nomes_norm_adm1_por_iso[iso].add(normalizar(nome_pt))

    capitais_features = []
    vistos_n0 = set()
    vistos_n1 = set()
    isos_com_n0 = set()
    n1_registrados_por_iso = defaultdict(list)

    # =========================================================================
    # 1) NÍVEL 0 E NÍVEL 1 — NATURAL EARTH 10M POPULATED PLACES
    # =========================================================================
    for feat in ne_places.get("features", []):
        props = feat.get("properties", {})
        geom = feat.get("geometry", {})
        if geom.get("type") != "Point":
            continue

        lng = round(float(geom["coordinates"][0]), 5)
        lat = round(float(geom["coordinates"][1]), 5)
        nome_cap = str(props.get("NAME_PT") or props.get("NAME") or "").strip()
        if not nome_cap:
            continue

        iso = str(props.get("ISO_A2") or "").upper().strip()
        if iso == "-99":
            iso = ""
        adm0_a3 = str(props.get("ADM0_A3") or "").upper().strip()
        nome_pais = (
            pais_pt_por_iso.get(iso)
            or pais_pt_por_adm0.get(adm0_a3)
            or str(props.get("SOV0NAME") or props.get("ADM0NAME") or "").strip()
        )

        fcla = str(props.get("FEATURECLA") or "")
        adm0cap = int(props.get("ADM0CAP") or 0)
        adm1cap = int(props.get("ADM1CAP") or 0)

        if (adm0cap == 1) or ("Admin-0 capital" in fcla):
            chave0 = (iso or normalizar(nome_pais), normalizar(nome_cap))
            if chave0 not in vistos_n0:
                vistos_n0.add(chave0)
                if iso:
                    isos_com_n0.add(iso)
                capitais_features.append({
                    "type": "Feature",
                    "properties": {
                        "id": f"cap_n0_{len(capitais_features)}",
                        "nome": nome_cap,
                        "regiao": nome_pais,
                        "pais": nome_pais,
                        "nivel": 0,
                        "capital": 1,
                        "fonte": "natural_earth_10m",
                    },
                    "geometry": {"type": "Point", "coordinates": [lng, lat]},
                })

        if (adm1cap == 1) or ("Admin-1 capital" in fcla):
            adm1_raw = str(props.get("ADM1NAME") or "").strip()
            regiao_pt = admin1_pt_por_chave.get((iso, normalizar(adm1_raw)), adm1_raw or nome_cap)
            chave1 = (iso or normalizar(nome_pais), normalizar(regiao_pt))
            if chave1 not in vistos_n1:
                vistos_n1.add(chave1)
                if iso:
                    n1_registrados_por_iso[iso].append({
                        "regiao_norm": normalizar(regiao_pt),
                        "cap_norm": normalizar(nome_cap),
                        "lat": lat,
                        "lng": lng,
                    })
                capitais_features.append({
                    "type": "Feature",
                    "properties": {
                        "id": f"cap_n1_{len(capitais_features)}",
                        "nome": nome_cap,
                        "regiao": regiao_pt,
                        "pais": nome_pais,
                        "nivel": 1,
                        "capital": 2,
                        "fonte": "natural_earth_10m",
                    },
                    "geometry": {"type": "Point", "coordinates": [lng, lat]},
                })

    # Complemento Nível 0 via GeoNames (PPLC) para microestados/territórios
    for c in sorted(sedes_gn, key=lambda x: -x["pop"]):
        iso = c["iso"]
        if c["fcode"] == "PPLC" and iso and iso not in isos_com_n0:
            nome_pais = pais_pt_por_iso.get(iso, iso)
            chave0 = (iso, normalizar(c["nome"]))
            if chave0 not in vistos_n0:
                vistos_n0.add(chave0)
                isos_com_n0.add(iso)
                capitais_features.append({
                    "type": "Feature",
                    "properties": {
                        "id": f"cap_n0_{len(capitais_features)}",
                        "nome": c["nome"],
                        "regiao": nome_pais,
                        "pais": nome_pais,
                        "nivel": 0,
                        "capital": 1,
                        "fonte": "geonames_pplc",
                    },
                    "geometry": {"type": "Point", "coordinates": [c["lng"], c["lat"]]},
                })

    # =========================================================================
    # 2) COMPLEMENTO NÍVEL 1 — EXATAMENTE 1 CAPITAL POR CÓDIGO ISO.ADM1 (GEONAMES)
    # Evita duplicidade dentro do mesmo departamento (ex.: Paraguai)
    # =========================================================================
    melhor_ppla_por_cod1 = {}
    for c in sedes_gn:
        if c["fcode"] != "PPLA" or not c["iso"] or not c["adm1"]:
            continue
        cod1 = c["cod1"]
        reg_nome = c["regiao_adm1"] or c["nome"]
        # Prioriza sede cujo nome coincide com o departamento/província ou que tenha maior população
        score = (
            1 if normalizar(c["nome"]) == normalizar(reg_nome) else 0,
            c["pop"],
        )
        if cod1 not in melhor_ppla_por_cod1 or score > melhor_ppla_por_cod1[cod1][0]:
            melhor_ppla_por_cod1[cod1] = (score, c)

    for cod1, (_, c) in sorted(melhor_ppla_por_cod1.items()):
        iso = c["iso"]
        nome_pais = pais_pt_por_iso.get(iso, iso)
        reg_nome = c["regiao_adm1"] or c["nome"]
        reg_pt = admin1_pt_por_chave.get((iso, normalizar(reg_nome)), reg_nome)
        reg_norm = normalizar(reg_pt)
        cap_norm = normalizar(c["nome"])

        # Verifica se essa divisão de 1º nível já foi preenchida pelo Natural Earth 10m
        ja_existe = False
        for reg_exist in n1_registrados_por_iso[iso]:
            if (
                reg_exist["regiao_norm"] == reg_norm
                or reg_exist["cap_norm"] == cap_norm
                or distancia_km(reg_exist["lat"], reg_exist["lng"], c["lat"], c["lng"]) < 25.0
            ):
                ja_existe = True
                break

        if ja_existe:
            continue

        chave1 = (iso, reg_norm or cod1)
        if chave1 not in vistos_n1:
            vistos_n1.add(chave1)
            n1_registrados_por_iso[iso].append({
                "regiao_norm": reg_norm,
                "cap_norm": cap_norm,
                "lat": c["lat"],
                "lng": c["lng"],
            })
            capitais_features.append({
                "type": "Feature",
                "properties": {
                    "id": f"cap_n1_{len(capitais_features)}",
                    "nome": c["nome"],
                    "regiao": reg_pt,
                    "pais": nome_pais,
                    "nivel": 1,
                    "capital": 2,
                    "fonte": "geonames_ppla",
                },
                "geometry": {"type": "Point", "coordinates": [c["lng"], c["lat"]]},
            })

    # =========================================================================
    # 3) NÍVEL 2 — EXATAMENTE 1 CAPITAL POR CÓDIGO ISO.ADM1.ADM2 (GEONAMES PPLA2)
    # =========================================================================
    melhor_ppla2_por_cod2 = {}
    for c in sedes_gn:
        if c["fcode"] != "PPLA2" or not c["iso"] or not c["adm1"]:
            continue
        cod2 = c["cod2"] if c["adm2"] else f"{c['cod1']}.{normalizar(c['nome'])}"
        reg2_nome = c["regiao_adm2"] or c["nome"]
        score = (
            1 if normalizar(c["nome"]) == normalizar(reg2_nome) else 0,
            c["pop"],
        )
        if cod2 not in melhor_ppla2_por_cod2 or score > melhor_ppla2_por_cod2[cod2][0]:
            melhor_ppla2_por_cod2[cod2] = (score, c)

    for cod2, (_, c) in sorted(melhor_ppla2_por_cod2.items()):
        iso = c["iso"]
        nome_pais = pais_pt_por_iso.get(iso, iso)
        reg2_nome = c["regiao_adm2"] or c["nome"]
        capitais_features.append({
            "type": "Feature",
            "properties": {
                "id": f"cap_n2_{len(capitais_features)}",
                "nome": c["nome"],
                "regiao": reg2_nome,
                "pais": nome_pais,
                "nivel": 2,
                "capital": 3,
                "fonte": "geonames_ppla2",
            },
            "geometry": {"type": "Point", "coordinates": [c["lng"], c["lat"]]},
        })

    # =========================================================================
    # 4) NÍVEL 3 — EXATAMENTE 1 CAPITAL POR CÓDIGO ISO.ADM1.ADM2.ADM3 (PPLA3)
    # =========================================================================
    melhor_ppla3_por_cod3 = {}
    for c in sedes_gn:
        if c["fcode"] != "PPLA3" or not c["iso"] or not c["adm1"]:
            continue
        cod3 = f"{c['cod2']}.{c['adm3']}" if c["adm3"] else f"{c['cod2']}.{normalizar(c['nome'])}"
        score = (c["pop"],)
        if cod3 not in melhor_ppla3_por_cod3 or score > melhor_ppla3_por_cod3[cod3][0]:
            melhor_ppla3_por_cod3[cod3] = (score, c)

    for cod3, (_, c) in sorted(melhor_ppla3_por_cod3.items()):
        iso = c["iso"]
        nome_pais = pais_pt_por_iso.get(iso, iso)
        capitais_features.append({
            "type": "Feature",
            "properties": {
                "id": f"cap_n3_{len(capitais_features)}",
                "nome": c["nome"],
                "regiao": c["nome"],
                "pais": nome_pais,
                "nivel": 3,
                "capital": 4,
                "fonte": "geonames_ppla3",
            },
            "geometry": {"type": "Point", "coordinates": [c["lng"], c["lat"]]},
        })

    # =========================================================================
    # 5) FILTRO CIRÚRGICO DE RÓTULOS INTRUSOS POR NÍVEL (EX.: DELEGATIONS NO ADMIN_LEVEL 40)
    # Só bloqueia rótulo no admin_level 40 se ele pertencer oficialmente ao Nível 2 (admin2Codes)
    # e NÃO existir no Nível 1 (admin1Codes) daquele país!
    # =========================================================================
    rotulos_v4 = extrair_rotulos_maptiler_z4_z6(MAPTILER_STYLE_URL)
    intrusos_por_level = defaultdict(set)

    for rot in rotulos_v4:
        adm_lvl = rot["adm_level"]
        if adm_lvl != 40:
            continue
        iso = rot["iso"]
        if not iso:
            continue
        adm1_set = nomes_norm_adm1_por_iso.get(iso, set())
        adm2_set = nomes_norm_adm2_por_iso.get(iso, set())
        if not adm1_set or not adm2_set:
            continue

        norms_rot = {normalizar(v) for v in rot["variantes"] if normalizar(v)}
        if not norms_rot:
            continue

        # Se o nome NÃO existe no Nível 1 do país, mas EXISTE no Nível 2 do país -> vazou de nível!
        if not (norms_rot & adm1_set) and (norms_rot & adm2_set):
            for v in rot["variantes"]:
                intrusos_por_level["40"].add(v)

    saida_intrusos = {lvl: sorted(nomes) for lvl, nomes in intrusos_por_level.items() if nomes}
    with open(ARQUIVO_INTRUSOS_SAIDA, "w", encoding="utf-8") as f_int:
        json.dump(saida_intrusos, f_int, ensure_ascii=False, indent=2)

    with open(ARQUIVO_CAPITAIS_SAIDA, "w", encoding="utf-8") as f_cap:
        json.dump({"type": "FeatureCollection", "features": capitais_features}, f_cap, ensure_ascii=False, separators=(",", ":"))

    total_intrusos = sum(len(v) for v in saida_intrusos.values())
    resumo = {n: sum(1 for f in capitais_features if f["properties"]["nivel"] == n) for n in (0, 1, 2, 3)}
    print(
        f"Concluído: {len(capitais_features)} capitais salvas em {ARQUIVO_CAPITAIS_SAIDA} {resumo} | "
        f"{total_intrusos} rótulos vazados entre níveis salvos em {ARQUIVO_INTRUSOS_SAIDA}.",
        flush=True,
    )


if __name__ == "__main__":
    executar()