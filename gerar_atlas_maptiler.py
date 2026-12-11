import csv
import gzip
import io
import json
import re
import unicodedata
import urllib.request
import zipfile
from collections import defaultdict

# Fontes oficiais: Natural Earth 10m (Níveis 0 e 1) + GeoNames (Níveis 2 e 3 + complemento N0/N1)
NE_PLACES_10M_URL = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_populated_places.geojson"
NE_ADMIN1_10M_URL = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_admin_1_states_provinces.geojson"
NE_ADMIN0_10M_URL = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_admin_0_countries.geojson"

GEONAMES_CITIES_URL = "https://download.geonames.org/export/dump/cities5000.zip"
GEONAMES_ADMIN1_URL = "https://download.geonames.org/export/dump/admin1CodesASCII.txt"
GEONAMES_ADMIN2_URL = "https://download.geonames.org/export/dump/admin2Codes.txt"

ARQUIVO_CAPITAIS_SAIDA = "capitais.geojson"
ARQUIVO_INTRUSOS_SAIDA = "rotulos_intrusos.json"


def normalizar(texto):
    if not texto:
        return ""
    s = unicodedata.normalize("NFKD", str(texto)).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"\s*\([^)]*\)", "", s).strip()
    return re.sub(r"[^a-z0-9]", "", s.lower()).replace("k", "c").replace("y", "i")


def baixar_bytes(url, timeout=45):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "AtlasMundialSeculoXXI/43.0 (https://minjoaoperes.github.io)"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        return gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw


def baixar_json(url, timeout=45):
    return json.loads(baixar_bytes(url, timeout=timeout).decode("utf-8"))


def baixar_texto(url, timeout=45):
    return baixar_bytes(url, timeout=timeout).decode("utf-8", errors="replace")


def carregar_dicionarios_geonames():
    print("Baixando tabelas administrativas e cidades do GeoNames...", flush=True)
    nomes_admin1 = {}
    for linha in baixar_texto(GEONAMES_ADMIN1_URL).splitlines():
        partes = linha.split("\t")
        if len(partes) >= 2:
            nomes_admin1[partes[0].strip()] = partes[1].strip()

    nomes_admin2 = {}
    for linha in baixar_texto(GEONAMES_ADMIN2_URL).splitlines():
        partes = linha.split("\t")
        if len(partes) >= 2:
            nomes_admin2[partes[0].strip()] = partes[1].strip()

    zip_raw = baixar_bytes(GEONAMES_CITIES_URL, timeout=60)
    cidades_gn = []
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
                cidades_gn.append({
                    "nome": nome_cidade,
                    "fcode": fcode,
                    "iso": iso,
                    "adm1": adm1,
                    "adm2": adm2,
                    "adm3": adm3,
                    "regiao_adm1": nomes_admin1.get(f"{iso}.{adm1}", ""),
                    "regiao_adm2": nomes_admin2.get(f"{iso}.{adm1}.{adm2}", ""),
                    "lat": lat,
                    "lng": lng,
                    "pop": pop,
                })

    print(f"GeoNames carregado: {len(cidades_gn)} sedes administrativas (PPLC/PPLA/PPLA2/PPLA3).", flush=True)
    return cidades_gn


def executar():
    print("Baixando bases Natural Earth 10m (Admin 0, Admin 1 e Populated Places)...", flush=True)
    ne_admin0 = baixar_json(NE_ADMIN0_10M_URL)
    ne_admin1 = baixar_json(NE_ADMIN1_10M_URL)
    ne_places = baixar_json(NE_PLACES_10M_URL)
    cidades_gn = carregar_dicionarios_geonames()

    # Mapa de nomes oficiais de países em português (Natural Earth 10m Admin 0)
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

    # Mapa de nomes oficiais de subdivisões de 1º nível em português (Natural Earth 10m Admin 1)
    admin1_pt_por_chave = {}
    isos_com_admin1 = set()
    for feat in ne_admin1.get("features", []):
        props = feat.get("properties", {})
        iso = str(props.get("iso_a2") or "").upper().strip()
        nome_en = str(props.get("name") or "").strip()
        nome_pt = str(props.get("name_pt") or nome_en).strip()
        if iso and iso != "-99":
            isos_com_admin1.add(iso)
            if nome_en:
                admin1_pt_por_chave[(iso, normalizar(nome_en))] = nome_pt
            if nome_pt:
                admin1_pt_por_chave[(iso, normalizar(nome_pt))] = nome_pt

    capitais_features = []
    vistos_n0 = set()
    vistos_n1 = set()
    isos_com_n0 = set()
    n1_por_iso = defaultdict(set)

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

        eh_n0 = (adm0cap == 1) or ("Admin-0 capital" in fcla)
        eh_n1 = (adm1cap == 1) or ("Admin-1 capital" in fcla)

        if eh_n0:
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

        if eh_n1:
            adm1_raw = str(props.get("ADM1NAME") or "").strip()
            regiao_pt = admin1_pt_por_chave.get((iso, normalizar(adm1_raw)), adm1_raw or nome_cap)
            chave1 = (iso or normalizar(nome_pais), normalizar(regiao_pt))
            if chave1 not in vistos_n1:
                vistos_n1.add(chave1)
                if iso:
                    n1_por_iso[iso].add(normalizar(regiao_pt))
                    n1_por_iso[iso].add(normalizar(nome_cap))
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

    # Complemento Nível 0 e Nível 1 via GeoNames (PPLC / PPLA) apenas onde o Natural Earth 10m omitiu
    for c in sorted(cidades_gn, key=lambda x: -x["pop"]):
        iso = c["iso"]
        nome_pais = pais_pt_por_iso.get(iso, iso)

        if c["fcode"] == "PPLC" and iso and iso not in isos_com_n0:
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

        if c["fcode"] == "PPLA" and iso:
            reg_nome = c["regiao_adm1"] or c["nome"]
            reg_pt = admin1_pt_por_chave.get((iso, normalizar(reg_nome)), reg_nome)
            chave1 = (iso, normalizar(reg_pt))
            if chave1 not in vistos_n1 and normalizar(reg_pt) not in n1_por_iso[iso] and normalizar(c["nome"]) not in n1_por_iso[iso]:
                vistos_n1.add(chave1)
                n1_por_iso[iso].add(normalizar(reg_pt))
                n1_por_iso[iso].add(normalizar(c["nome"]))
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
    # 2) NÍVEL 2 E NÍVEL 3 — GEONAMES (PPLA2 E PPLA3)
    # =========================================================================
    vistos_n2 = set()
    vistos_n3 = set()

    # Ordena por população decrescente para que, se houver mais de um registro no mesmo distrito, prevaleça a sede principal
    for c in sorted(cidades_gn, key=lambda x: -x["pop"]):
        iso = c["iso"]
        nome_pais = pais_pt_por_iso.get(iso, iso)

        if c["fcode"] == "PPLA2":
            chave_div2 = (iso, c["adm1"], c["adm2"] or normalizar(c["nome"]))
            if chave_div2 in vistos_n2:
                continue
            vistos_n2.add(chave_div2)
            regiao_n2 = c["regiao_adm2"] or c["nome"]
            capitais_features.append({
                "type": "Feature",
                "properties": {
                    "id": f"cap_n2_{len(capitais_features)}",
                    "nome": c["nome"],
                    "regiao": regiao_n2,
                    "pais": nome_pais,
                    "nivel": 2,
                    "capital": 3,
                    "fonte": "geonames_ppla2",
                },
                "geometry": {"type": "Point", "coordinates": [c["lng"], c["lat"]]},
            })

        elif c["fcode"] == "PPLA3":
            chave_div3 = (iso, c["adm1"], c["adm2"], c["adm3"] or normalizar(c["nome"]))
            if chave_div3 in vistos_n3:
                continue
            vistos_n3.add(chave_div3)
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

    # Zera rotulos_intrusos.json para não ocultar nenhum rótulo válido do mapa
    with open(ARQUIVO_INTRUSOS_SAIDA, "w", encoding="utf-8") as f_int:
        json.dump({}, f_int, ensure_ascii=False, indent=2)

    with open(ARQUIVO_CAPITAIS_SAIDA, "w", encoding="utf-8") as f_cap:
        json.dump({"type": "FeatureCollection", "features": capitais_features}, f_cap, ensure_ascii=False, separators=(",", ":"))

    resumo = {n: sum(1 for f in capitais_features if f["properties"]["nivel"] == n) for n in (0, 1, 2, 3)}
    print(f"Concluído com sucesso: {len(capitais_features)} capitais salvas em {ARQUIVO_CAPITAIS_SAIDA} {resumo}.", flush=True)


if __name__ == "__main__":
    executar()
