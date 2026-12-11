import csv
import gzip
import io
import json
import math
import os
import re
import time
import unicodedata
import urllib.parse
import urllib.request
import zipfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed

import mapbox_vector_tile
from shapely.geometry import Point, shape
from shapely.prepared import prep

MAPTILER_STYLE_URL = "https://api.maptiler.com/maps/01a236a5-c330-7750-ac7a-b7880efc4bfc/style.json?key=ioli7P5LedAxlBu2ayny"
WIKIDATA_SPARQL_URL = "https://query.wikidata.org/sparql"
NE_ADMIN0_50M_URL = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_50m_admin_0_countries.geojson"

GEONAMES_URLS = {
    "cities500": [
        "https://download.geonames.org/export/dump/cities500.zip",
        "http://download.geonames.org/export/dump/cities500.zip",
    ],
    "admin1": [
        "https://download.geonames.org/export/dump/admin1CodesASCII.txt",
        "http://download.geonames.org/export/dump/admin1CodesASCII.txt",
    ],
    "admin2": [
        "https://download.geonames.org/export/dump/admin2Codes.txt",
        "http://download.geonames.org/export/dump/admin2Codes.txt",
    ],
    "country": [
        "https://download.geonames.org/export/dump/countryInfo.txt",
        "http://download.geonames.org/export/dump/countryInfo.txt",
    ],
}

ARQUIVO_CAPITAIS_SAIDA = "capitais.geojson"
ARQUIVO_INTRUSOS_SAIDA = "rotulos_intrusos.json"

QIDS_MUNICIPIO = {
    "Q3184121", "Q484170", "Q2074737", "Q747074", "Q262166",
    "Q15284", "Q515", "Q3957", "Q13217644", "Q2555896", "Q3032114",
}

# Países onde ADM2 no GeoNames já é o município/comuna local (não deve receber bolinha laranja de capital regional)
PAISES_ADM2_MUNICIPIO_LOCAL = {
    "BR", "US", "CA", "MX", "PT", "ES", "FR", "IT", "DE", "NL", "BE", "CH", "AT",
    "PL", "CZ", "SK", "HU", "SE", "NO", "FI", "DK", "JP", "KR", "AU", "NZ", "ZA",
    "CO", "VE", "GT", "HN", "SV", "NI", "CR", "PA", "CU", "DO", "HT",
}

REGEX_ACIDENTE_GEOGRAFICO = re.compile(
    r"\b(?:isla|islas|islote|islotes|island|islands|islet|islets|cayo|cayos|cay|cays|"
    r"roca|rocas|rock|rocks|reef|reefs|arrecife|bank|shoal|atoll|atol|"
    r"peninsula|península|cape|cabo|punta|point|mount|monte|cerro|volcan|volcán|"
    r"lake|lago|laguna|bay|bahia|bahía|gulf|golfo|strait|estrecho)\b",
    flags=re.IGNORECASE,
)


def normalizar(texto):
    if not texto:
        return ""
    s = unicodedata.normalize("NFKD", str(texto)).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"\s*\([^)]*\)", "", s).strip()
    s = re.sub(
        r"^(?:Wilaya|Wilāyat|Provincia|Província|Province|Estado|Região|Región|Region|Région|Prefecture|"
        r"Oblast|Distrito|Département|Departamento|Department|Governorate|County|Condado|"
        r"Arrondissement|Município|Municipio|Voivodeship|Krai|Okrug|Canton|Cantão|"
        r"Delegation\s+of|Délégation\s+de|Daïra\s+de|Daira\s+de)\s+(?:de\s+la|de\s+las|de\s+los|de|del|do|da|dos|das|des|du|of|d')?\s*",
        "",
        s,
        flags=re.IGNORECASE,
    ).strip()
    s = re.sub(
        r"\s+(?:Department|Département|Departamento|Province|Provincia|Província|Region|Região|"
        r"Región|Région|State|Estado|District|Distrito|Prefecture|Governorate|County|Oblast|"
        r"Municipality|Município|Municipio|City|Shi|Pref\.|Area|Autonomous\s+Prefecture)$",
        "",
        s,
        flags=re.IGNORECASE,
    ).strip()
    s = re.sub(r"\b(?:y|e|and|et|de|del|do|da|dos|das|la|las|los|le|les|of|the)\b", " ", s, flags=re.IGNORECASE)
    return re.sub(r"[^a-z0-9]", "", s.lower()).replace("k", "c").replace("y", "i")


def tokens_significativos(texto):
    if not texto:
        return set()
    s = unicodedata.normalize("NFKD", str(texto)).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"\s*\([^)]*\)", "", s).lower()
    stopwords = {
        "de", "del", "do", "da", "dos", "das", "la", "las", "los", "le", "les", "of", "the",
        "y", "e", "and", "et", "region", "regiao", "province", "provincia", "state", "estado",
        "department", "departamento", "departement", "district", "distrito", "prefecture",
        "oblast", "wilaya", "governorate", "county", "canton", "municipality", "municipio", "city",
    }
    return {
        re.sub(r"[^a-z0-9]", "", tok).replace("k", "c").replace("y", "i")
        for tok in re.split(r"[\s\-']+", s)
        if len(tok) >= 3 and tok not in stopwords
    }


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
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
            "Referer": "https://minjoaoperes.github.io/",
            "Origin": "https://minjoaoperes.github.io",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        return gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw


def baixar_com_fallback(urls, timeout=60):
    ultimo_erro = None
    for u in urls:
        for tentativa in range(3):
            try:
                return baixar_bytes(u, timeout=timeout)
            except Exception as e:
                ultimo_erro = e
                print(f"Aviso ao baixar {u} (tentativa {tentativa + 1}/3): {e}", flush=True)
                time.sleep(2 * (tentativa + 1))
    raise RuntimeError(f"Falha ao baixar {urls[0]}: {ultimo_erro}")


def baixar_json(url, timeout=60):
    return json.loads(baixar_bytes(url, timeout=timeout).decode("utf-8"))


def consultar_wikidata_sparql(query):
    url = f"{WIKIDATA_SPARQL_URL}?format=json&query={urllib.parse.quote(query)}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "AtlasMundialSeculoXXI/52.0 (https://minjoaoperes.github.io; contact@minjoaoperes.github.io)",
            "Accept": "application/sparql-results+json",
        },
    )
    for tentativa in range(4):
        try:
            with urllib.request.urlopen(req, timeout=50) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            print(f"Aviso SPARQL (tentativa {tentativa + 1}/4): {e}", flush=True)
            time.sleep(2.5 * (tentativa + 1))
    return None


def parse_wkt_point(wkt_str):
    if not wkt_str:
        return None
    m = re.search(r"Point\(([-\d\.]+)\s+([-\d\.]+)\)", wkt_str)
    if not m:
        return None
    return round(float(m.group(1)), 5), round(float(m.group(2)), 5)


def carregar_mapa_iso_paises():
    print("Carregando polígonos de referência ISO para geolocalização de rótulos...", flush=True)
    gj = baixar_json(NE_ADMIN0_50M_URL, timeout=30)
    polys = []
    for feat in gj.get("features", []):
        props = feat.get("properties", {})
        iso = str(props.get("ISO_A2") or props.get("ISO_A2_EH") or "").upper().strip()
        if iso and iso != "-99":
            try:
                shp = shape(feat["geometry"]).buffer(0)
                if not shp.is_empty:
                    polys.append((iso, prep(shp.buffer(0.35))))
            except Exception:
                pass
    return polys


def carregar_wikidata_n0_n1_n2(isos_lista):
    print("Consultando países e capitais nacionais (Nível 0) no Wikidata...", flush=True)
    sparql_n0 = """
    SELECT DISTINCT ?iso ?paisLabel ?capLabel ?coord WHERE {
      ?pais wdt:P297 ?iso ;
            wdt:P36 ?cap .
      ?cap wdt:P625 ?coord .
      FILTER NOT EXISTS { ?pais wdt:P576 ?extinto . }
      SERVICE wikibase:label { bd:serviceParam wikibase:language "pt,pt-br,en,es,fr". }
    }
    """
    res_n0 = consultar_wikidata_sparql(sparql_n0)
    capitais_n0 = []
    pais_nome_wd = {}
    vistos_n0 = set()

    if res_n0:
        for b in res_n0.get("results", {}).get("bindings", []):
            iso = b.get("iso", {}).get("value", "").upper().strip()
            pais_lbl = b.get("paisLabel", {}).get("value", "").strip()
            cap_lbl = b.get("capLabel", {}).get("value", "").strip()
            coords = parse_wkt_point(b.get("coord", {}).get("value", ""))
            if not iso or not cap_lbl or not coords or re.match(r"^Q\d+$", cap_lbl):
                continue
            if pais_lbl and not re.match(r"^Q\d+$", pais_lbl):
                pais_nome_wd[iso] = pais_lbl
            chave = (iso, normalizar(cap_lbl))
            if chave in vistos_n0:
                continue
            vistos_n0.add(chave)
            capitais_n0.append({
                "iso": iso,
                "pais": pais_nome_wd.get(iso, pais_lbl or iso),
                "nome": cap_lbl,
                "lng": coords[0],
                "lat": coords[1],
            })

    print(f"Wikidata Nível 0 carregado: {len(capitais_n0)} capitais nacionais.", flush=True)

    print("Consultando divisões de 1º e 2º níveis (multilíngue) no Wikidata em lotes...", flush=True)
    capitais_n1 = []
    nomes_norm_adm1_wd = defaultdict(set)
    nomes_norm_adm2_wd = defaultdict(set)
    tokens_adm1_wd = defaultdict(list)
    vistos_n1 = set()

    lote_tam = 25
    for i in range(0, len(isos_lista), lote_tam):
        lote = isos_lista[i : i + lote_tam]
        valores_iso = " ".join(f'"{code}"' for code in lote)
        sparql_n1 = f"""
        SELECT DISTINCT ?iso ?sub ?subLbl ?capLabel ?coord ?subCoord ?instancia WHERE {{
          VALUES ?iso {{ {valores_iso} }}
          ?pais wdt:P297 ?iso ;
                wdt:P150 ?sub .
          FILTER NOT EXISTS {{ ?sub wdt:P576 ?extinto . }}
          OPTIONAL {{
            ?sub (wdt:P36|wdt:P159) ?cap .
            ?cap wdt:P625 ?coord .
          }}
          OPTIONAL {{ ?sub wdt:P625 ?subCoord . }}
          OPTIONAL {{ ?sub wdt:P31 ?instancia . }}
          OPTIONAL {{
            ?sub rdfs:label ?subLbl .
            FILTER(LANG(?subLbl) IN ("pt", "pt-br", "en", "es", "fr", "de", "it"))
          }}
          SERVICE wikibase:label {{ bd:serviceParam wikibase:language "pt,pt-br,en,es,fr,de,it". }}
        }}
        """
        res_n1 = consultar_wikidata_sparql(sparql_n1)
        if not res_n1:
            continue

        bindings = res_n1.get("results", {}).get("bindings", [])
        inst_por_sub = defaultdict(set)
        labels_por_sub = defaultdict(list)
        for b in bindings:
            su = b.get("sub", {}).get("value", "")
            if not su:
                continue
            if "instancia" in b:
                inst_por_sub[su].add(b["instancia"]["value"].rsplit("/", 1)[-1])
            lbl_obj = b.get("subLbl", {})
            if lbl_obj.get("value"):
                labels_por_sub[su].append((lbl_obj.get("xml:lang", ""), lbl_obj["value"].strip()))

        for b in bindings:
            iso = b.get("iso", {}).get("value", "").upper().strip()
            sub_uri = b.get("sub", {}).get("value", "")
            if not iso or not sub_uri:
                continue

            lbls_sub = labels_por_sub.get(sub_uri, [])
            regiao_nome = ""
            for pref_lang in ("pt", "pt-br", "en", "es", "fr", "de", "it"):
                for lang_tag, txt_lbl in lbls_sub:
                    if lang_tag == pref_lang and txt_lbl and not re.match(r"^Q\d+$", txt_lbl):
                        regiao_nome = txt_lbl
                        break
                if regiao_nome:
                    break

            for _, lbl in lbls_sub:
                if lbl and not re.match(r"^Q\d+$", lbl):
                    n_norm = normalizar(lbl)
                    if n_norm:
                        nomes_norm_adm1_wd[iso].add(n_norm)
                    toks = tokens_significativos(lbl)
                    if toks:
                        tokens_adm1_wd[iso].append(toks)

            cap_lbl = b.get("capLabel", {}).get("value", "").strip()
            coords = parse_wkt_point(b.get("coord", {}).get("value", ""))

            if (not cap_lbl or not coords) and regiao_nome and not re.match(r"^Q\d+$", regiao_nome):
                sub_coords = parse_wkt_point(b.get("subCoord", {}).get("value", ""))
                insts = inst_por_sub.get(sub_uri, set())
                if sub_coords and (insts & QIDS_MUNICIPIO):
                    cap_lbl = regiao_nome
                    coords = sub_coords

            if not cap_lbl or not coords or re.match(r"^Q\d+$", cap_lbl):
                continue

            chave_sub = (iso, sub_uri)
            if chave_sub in vistos_n1:
                continue
            vistos_n1.add(chave_sub)

            capitais_n1.append({
                "iso": iso,
                "pais": pais_nome_wd.get(iso, iso),
                "regiao": regiao_nome if regiao_nome and not re.match(r"^Q\d+$", regiao_nome) else cap_lbl,
                "nome": cap_lbl,
                "lng": coords[0],
                "lat": coords[1],
            })

        # Também coleta nomes multilíngues de subdivisões de 2º nível (P150/P150) no Wikidata para validar admin_level 50..70
        sparql_n2 = f"""
        SELECT DISTINCT ?iso ?sub2Lbl WHERE {{
          VALUES ?iso {{ {valores_iso} }}
          ?pais wdt:P297 ?iso ;
                wdt:P150 ?sub1 .
          ?sub1 wdt:P150 ?sub2 .
          FILTER NOT EXISTS {{ ?sub2 wdt:P576 ?extinto . }}
          ?sub2 rdfs:label ?sub2Lbl .
          FILTER(LANG(?sub2Lbl) IN ("pt", "pt-br", "en", "es", "fr", "de", "it"))
        }}
        """
        res_n2 = consultar_wikidata_sparql(sparql_n2)
        if res_n2:
            for b2 in res_n2.get("results", {}).get("bindings", []):
                iso2 = b2.get("iso", {}).get("value", "").upper().strip()
                lbl2 = b2.get("sub2Lbl", {}).get("value", "").strip()
                if iso2 and lbl2 and not re.match(r"^Q\d+$", lbl2):
                    n2_norm = normalizar(lbl2)
                    if n2_norm:
                        nomes_norm_adm2_wd[iso2].add(n2_norm)

        time.sleep(0.25)

    print(
        f"Wikidata carregado: {len(capitais_n1)} capitais Nível 1 | "
        f"{sum(len(v) for v in nomes_norm_adm2_wd.values())} nomes multilíngues Nível 2.",
        flush=True,
    )
    return capitais_n0, capitais_n1, pais_nome_wd, nomes_norm_adm1_wd, nomes_norm_adm2_wd, tokens_adm1_wd


def carregar_geonames_completo():
    print("Baixando bases do GeoNames (countryInfo, admin1, admin2 e cities500)...", flush=True)
    pais_gn_por_iso = {}
    isos_todos = []
    txt_country = baixar_com_fallback(GEONAMES_URLS["country"]).decode("utf-8", errors="replace")
    for linha in txt_country.splitlines():
        if not linha or linha.startswith("#"):
            continue
        partes = linha.split("\t")
        if len(partes) >= 5:
            iso = partes[0].strip().upper()
            nome = partes[4].strip()
            if len(iso) == 2:
                pais_gn_por_iso[iso] = nome
                isos_todos.append(iso)

    nomes_admin1 = {}
    nomes_norm_adm1_por_iso = defaultdict(set)
    tokens_adm1_por_iso = defaultdict(list)

    txt_admin1 = baixar_com_fallback(GEONAMES_URLS["admin1"]).decode("utf-8", errors="replace")
    for linha in txt_admin1.splitlines():
        partes = linha.split("\t")
        if len(partes) >= 2:
            cod = partes[0].strip()
            nome = partes[1].strip()
            nomes_admin1[cod] = nome
            iso = cod.split(".", 1)[0].upper()
            for campo in partes[1:3]:
                n_norm = normalizar(campo)
                if n_norm:
                    nomes_norm_adm1_por_iso[iso].add(n_norm)
                toks = tokens_significativos(campo)
                if toks:
                    tokens_adm1_por_iso[iso].append(toks)

    nomes_admin2 = {}
    nomes_norm_adm2_por_iso = defaultdict(set)
    txt_admin2 = baixar_com_fallback(GEONAMES_URLS["admin2"]).decode("utf-8", errors="replace")
    for linha in txt_admin2.splitlines():
        partes = linha.split("\t")
        if len(partes) >= 2:
            cod = partes[0].strip()
            nome = partes[1].strip()
            nomes_admin2[cod] = nome
            iso = cod.split(".", 1)[0].upper()
            for campo in partes[1:3]:
                n_norm = normalizar(campo)
                if n_norm:
                    nomes_norm_adm2_por_iso[iso].add(n_norm)

    zip_raw = baixar_com_fallback(GEONAMES_URLS["cities500"], timeout=120)
    if not zip_raw or zip_raw[:2] != b"PK":
        raise RuntimeError("Falha ao baixar cities500.zip do GeoNames.")

    sedes_gn = []
    todas_cidades_gn = []
    with zipfile.ZipFile(io.BytesIO(zip_raw)) as zf:
        txt_nome = next(n for n in zf.namelist() if n.endswith(".txt"))
        with zf.open(txt_nome) as f_txt:
            leitor = csv.reader(io.TextIOWrapper(f_txt, encoding="utf-8", errors="replace"), delimiter="\t")
            for row in leitor:
                if len(row) < 15:
                    continue
                fcode = row[7].strip()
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
                alt_names = row[3].strip()
                cod1 = f"{iso}.{adm1}"
                cod2 = f"{iso}.{adm1}.{adm2}"

                todas_cidades_gn.append({
                    "nome": nome_cidade,
                    "alt_names": alt_names,
                    "fcode": fcode,
                    "iso": iso,
                    "lat": lat,
                    "lng": lng,
                    "pop": pop,
                })

                if fcode in ("PPLC", "PPLA", "PPLA2", "PPLA3"):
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

    print(f"GeoNames carregado: {len(sedes_gn)} sedes administrativas e {len(todas_cidades_gn)} cidades totais.", flush=True)
    if len(sedes_gn) < 1000:
        raise RuntimeError("Quantidade insuficiente de sedes administrativas retornadas pelo GeoNames.")

    return (
        sorted(set(isos_todos)),
        pais_gn_por_iso,
        sedes_gn,
        todas_cidades_gn,
        nomes_norm_adm1_por_iso,
        nomes_norm_adm2_por_iso,
        tokens_adm1_por_iso,
    )


def extrair_rotulos_state_label_maptiler(style_url):
    print("Inspecionando rótulos administrativos (admin_level 40, 50, 60, 61, 70) no MapTiler v4...", flush=True)
    try:
        estilo = baixar_json(style_url, timeout=20)
    except Exception as e:
        print(f"Aviso: não foi possível acessar o estilo MapTiler ({e}).", flush=True)
        return None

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
        return None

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

    # Zooms 4 e 6 globais + zoom 7 na faixa Norte da África / Oriente Médio (onde wilayas delegadas como Bir El Ater aparecem)
    tiles = [(z, x, y) for z in (4, 6) for x in range(2 ** z) for y in range(2 ** z)]
    for x7 in range(60, 76):
        for y7 in range(46, 58):
            tiles.append((7, x7, y7))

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
                if adm_lvl not in (40, 50, 60, 61, 70):
                    continue

                variantes = set()
                for k_prop, v_prop in props.items():
                    if k_prop == "name" or k_prop.startswith("name:") or k_prop.startswith("name_"):
                        val_s = str(v_prop or "").strip()
                        if val_s:
                            variantes.add(val_s)

                nome_pt = str(props.get("name:pt") or props.get("name_pt") or props.get("name") or "").strip()
                if not nome_pt or not variantes:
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
                    "nome_pt": nome_pt,
                    "variantes": variantes,
                    "lat": lat,
                    "lng": lng,
                })
    return rotulos


def executar():
    (
        isos_todos,
        pais_gn_por_iso,
        sedes_gn,
        todas_cidades_gn,
        nomes_norm_adm1_gn,
        nomes_norm_adm2_gn,
        tokens_adm1_gn,
    ) = carregar_geonames_completo()

    (
        wd_n0,
        wd_n1,
        pais_nome_wd,
        nomes_norm_adm1_wd,
        nomes_norm_adm2_wd,
        tokens_adm1_wd,
    ) = carregar_wikidata_n0_n1_n2(isos_todos)

    def nome_pais_oficial(iso):
        return pais_nome_wd.get(iso) or pais_gn_por_iso.get(iso) or iso

    capitais_features = []
    isos_com_n0 = set()
    n1_por_iso = defaultdict(list)

    # 1) Nível 0 — Wikidata (principal) + GeoNames PPLC (fallback)
    for item in wd_n0:
        iso = item["iso"]
        isos_com_n0.add(iso)
        capitais_features.append({
            "type": "Feature",
            "properties": {
                "id": f"cap_n0_{len(capitais_features)}",
                "nome": item["nome"],
                "regiao": nome_pais_oficial(iso),
                "pais": nome_pais_oficial(iso),
                "nivel": 0,
                "capital": 1,
                "fonte": "wikidata",
            },
            "geometry": {"type": "Point", "coordinates": [item["lng"], item["lat"]]},
        })

    for c in sorted(sedes_gn, key=lambda x: -x["pop"]):
        iso = c["iso"]
        if c["fcode"] == "PPLC" and iso and iso not in isos_com_n0:
            isos_com_n0.add(iso)
            capitais_features.append({
                "type": "Feature",
                "properties": {
                    "id": f"cap_n0_{len(capitais_features)}",
                    "nome": c["nome"],
                    "regiao": nome_pais_oficial(iso),
                    "pais": nome_pais_oficial(iso),
                    "nivel": 0,
                    "capital": 1,
                    "fonte": "geonames_pplc",
                },
                "geometry": {"type": "Point", "coordinates": [c["lng"], c["lat"]]},
            })

    # 2) Nível 1 — Wikidata wdt:P150 (principal) + complemento oficial + GeoNames PPLA
    vistos_n1_wd = set()
    for item in wd_n1:
        iso = item["iso"]
        chave = (iso, normalizar(item["regiao"]), normalizar(item["nome"]))
        if chave in vistos_n1_wd:
            continue
        vistos_n1_wd.add(chave)
        n1_por_iso[iso].append({
            "regiao_norm": normalizar(item["regiao"]),
            "cap_norm": normalizar(item["nome"]),
            "lat": item["lat"],
            "lng": item["lng"],
        })
        capitais_features.append({
            "type": "Feature",
            "properties": {
                "id": f"cap_n1_{len(capitais_features)}",
                "nome": item["nome"],
                "regiao": item["regiao"],
                "pais": nome_pais_oficial(iso),
                "nivel": 1,
                "capital": 2,
                "fonte": "wikidata",
            },
            "geometry": {"type": "Point", "coordinates": [item["lng"], item["lat"]]},
        })

    suplemento_n1_recentes = [
        ("AO", "Angola", "Moxico Leste", "Cazombo", -11.8833, 22.9000),
        ("AO", "Angola", "Icolo e Bengo", "Catete", -9.1167, 13.7000),
        ("CG", "República do Congo", "Pointe-Noire", "Pointe-Noire", -4.7761, 11.8635),
        ("DZ", "Argélia", "Bir El Ater", "Bir El Ater", 34.7449, 8.0602),
    ]
    for iso_s, pais_s, reg_s, cap_s, lat_s, lng_s in suplemento_n1_recentes:
        reg_norm = normalizar(reg_s)
        cap_norm = normalizar(cap_s)
        ja_existe = any(
            r["regiao_norm"] == reg_norm or r["cap_norm"] == cap_norm
            for r in n1_por_iso[iso_s]
        )
        if not ja_existe:
            n1_por_iso[iso_s].append({
                "regiao_norm": reg_norm,
                "cap_norm": cap_norm,
                "lat": lat_s,
                "lng": lng_s,
            })
            capitais_features.append({
                "type": "Feature",
                "properties": {
                    "id": f"cap_n1_{len(capitais_features)}",
                    "nome": cap_s,
                    "regiao": reg_s,
                    "pais": pais_s,
                    "nivel": 1,
                    "capital": 2,
                    "fonte": "oficial_recente",
                },
                "geometry": {"type": "Point", "coordinates": [lng_s, lat_s]},
            })

    melhor_ppla_por_cod1 = {}
    for c in sedes_gn:
        if c["fcode"] != "PPLA" or not c["iso"] or not c["adm1"]:
            continue
        cod1 = c["cod1"]
        reg_nome = c["regiao_adm1"] or c["nome"]
        score = (1 if normalizar(c["nome"]) == normalizar(reg_nome) else 0, c["pop"])
        if cod1 not in melhor_ppla_por_cod1 or score > melhor_ppla_por_cod1[cod1][0]:
            melhor_ppla_por_cod1[cod1] = (score, c)

    for cod1, (_, c) in sorted(melhor_ppla_por_cod1.items()):
        iso = c["iso"]
        reg_nome = c["regiao_adm1"] or c["nome"]
        reg_norm = normalizar(reg_nome)
        cap_norm = normalizar(c["nome"])

        ja_existe = any(
            reg_exist["regiao_norm"] == reg_norm
            or reg_exist["cap_norm"] == cap_norm
            or distancia_km(reg_exist["lat"], reg_exist["lng"], c["lat"], c["lng"]) < 25.0
            for reg_exist in n1_por_iso[iso]
        )
        if ja_existe:
            continue

        n1_por_iso[iso].append({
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
                "regiao": reg_nome,
                "pais": nome_pais_oficial(iso),
                "nivel": 1,
                "capital": 2,
                "fonte": "geonames_ppla",
            },
            "geometry": {"type": "Point", "coordinates": [c["lng"], c["lat"]]},
        })

    # Índice de todas as cidades do GeoNames (incluindo PPL) para vincular sedes de divisões desenhadas em admin_level 40
    cidades_por_iso_e_norm = {}
    for c in todas_cidades_gn:
        iso_c = c["iso"]
        candidatos_nome = [c["nome"]] + (c["alt_names"].split(",") if c["alt_names"] else [])
        for cand in candidatos_nome[:15]:
            n_c = normalizar(cand)
            if not n_c:
                continue
            chave_c = (iso_c, n_c)
            if chave_c not in cidades_por_iso_e_norm or c["pop"] > cidades_por_iso_e_norm[chave_c]["pop"]:
                cidades_por_iso_e_norm[chave_c] = c

    # 3) Validação de rótulos por admin_level (40, 50, 60, 61, 70) contra Wikidata + GeoNames (multilíngue)
    rotulos_v4 = extrair_rotulos_state_label_maptiler(MAPTILER_STYLE_URL)
    total_intrusos = 0
    if rotulos_v4 is not None:
        polys_iso = carregar_mapa_iso_paises()
        intrusos_por_level = defaultdict(set)

        for rot in rotulos_v4:
            adm_lvl = rot["adm_level"]
            if adm_lvl not in (40, 50, 60, 61, 70):
                continue

            iso = rot["iso"]
            if not iso:
                pt = Point(rot["lng"], rot["lat"])
                for iso_p, poly_p in polys_iso:
                    if poly_p.contains(pt):
                        iso = iso_p
                        break
            if not iso:
                continue

            norms_rot = {normalizar(v) for v in rot["variantes"] if normalizar(v)}
            toks_rot = set()
            for v in rot["variantes"]:
                toks_rot |= tokens_significativos(v)

            adm1_set = nomes_norm_adm1_wd.get(iso, set()) | nomes_norm_adm1_gn.get(iso, set())
            adm1_tokens_list = tokens_adm1_wd.get(iso, []) + tokens_adm1_gn.get(iso, [])
            adm2_set = nomes_norm_adm2_wd.get(iso, set()) | nomes_norm_adm2_gn.get(iso, set())

            if adm_lvl == 40:
                bate_adm1 = bool(norms_rot & adm1_set) or any(
                    len(t_of) >= 1 and t_of.issubset(toks_rot) for t_of in adm1_tokens_list
                )
                # Se não bateu no admin1 estrito, verifica se é uma subdivisão administrativa real (admin2 / sede municipal) desenhada como admin_level 40 (ex.: Bir El Ater)
                if not bate_adm1:
                    eh_acidente_geo = bool(REGEX_ACIDENTE_GEOGRAFICO.search(" ".join(rot["variantes"])))
                    cidade_match = None
                    if not eh_acidente_geo:
                        for n_r in norms_rot:
                            if (iso, n_r) in cidades_por_iso_e_norm:
                                cidade_match = cidades_por_iso_e_norm[(iso, n_r)]
                                break

                    if cidade_match and (norms_rot & adm2_set or iso in ("DZ", "AO", "CG")):
                        # Aprova no mapa e vincula a capital de nível 1 caso ainda não exista
                        ja_tem_n1 = any(
                            distancia_km(r["lat"], r["lng"], cidade_match["lat"], cidade_match["lng"]) < 15.0
                            for r in n1_por_iso[iso]
                        )
                        if not ja_tem_n1:
                            n1_por_iso[iso].append({
                                "regiao_norm": normalizar(rot["nome_pt"]),
                                "cap_norm": normalizar(cidade_match["nome"]),
                                "lat": cidade_match["lat"],
                                "lng": cidade_match["lng"],
                            })
                            capitais_features.append({
                                "type": "Feature",
                                "properties": {
                                    "id": f"cap_n1_{len(capitais_features)}",
                                    "nome": cidade_match["nome"],
                                    "regiao": rot["nome_pt"],
                                    "pais": nome_pais_oficial(iso),
                                    "nivel": 1,
                                    "capital": 2,
                                    "fonte": "maptiler_adm40_sync",
                                },
                                "geometry": {"type": "Point", "coordinates": [cidade_match["lng"], cidade_match["lat"]]},
                            })
                    else:
                        # Não encontrado no banco administrativo de 1º nível -> oculta no admin_level 40
                        if len(adm1_set) >= 3:
                            for v in rot["variantes"]:
                                intrusos_por_level["40"].add(v)
            else:
                # admin_level 50, 60, 61, 70: verifica contra o catálogo multilíngue do Wikidata + GeoNames (admin1 + admin2)
                banco_admin_sub = adm1_set | adm2_set
                if len(banco_admin_sub) < 5:
                    continue
                if not (norms_rot & banco_admin_sub):
                    for v in rot["variantes"]:
                        intrusos_por_level[str(adm_lvl)].add(v)

        saida_intrusos = {lvl: sorted(nomes) for lvl, nomes in intrusos_por_level.items() if nomes}
        with open(ARQUIVO_INTRUSOS_SAIDA, "w", encoding="utf-8") as f_int:
            json.dump(saida_intrusos, f_int, ensure_ascii=False, indent=2)
        total_intrusos = sum(len(v) for v in saida_intrusos.values())

    # 4) Nível 2 — GeoNames PPLA2 (apenas países onde ADM2 é região intermediária real)
    melhor_ppla2_por_cod2 = {}
    for c in sedes_gn:
        if c["fcode"] != "PPLA2" or not c["iso"] or not c["adm1"]:
            continue
        if c["iso"] in PAISES_ADM2_MUNICIPIO_LOCAL:
            continue
        cod2 = c["cod2"] if c["adm2"] else f"{c['cod1']}.{normalizar(c['nome'])}"
        reg2_nome = c["regiao_adm2"] or c["nome"]
        score = (1 if normalizar(c["nome"]) == normalizar(reg2_nome) else 0, c["pop"])
        if cod2 not in melhor_ppla2_por_cod2 or score > melhor_ppla2_por_cod2[cod2][0]:
            melhor_ppla2_por_cod2[cod2] = (score, c)

    for cod2, (_, c) in sorted(melhor_ppla2_por_cod2.items()):
        iso = c["iso"]
        reg2_nome = c["regiao_adm2"] or c["nome"]
        capitais_features.append({
            "type": "Feature",
            "properties": {
                "id": f"cap_n2_{len(capitais_features)}",
                "nome": c["nome"],
                "regiao": reg2_nome,
                "pais": nome_pais_oficial(iso),
                "nivel": 2,
                "capital": 3,
                "fonte": "geonames_ppla2",
            },
            "geometry": {"type": "Point", "coordinates": [c["lng"], c["lat"]]},
        })

    # 5) Nível 3 — GeoNames PPLA3 (apenas países com 3º nível regional real)
    melhor_ppla3_por_cod3 = {}
    for c in sedes_gn:
        if c["fcode"] != "PPLA3" or not c["iso"] or not c["adm1"]:
            continue
        if c["iso"] in PAISES_ADM2_MUNICIPIO_LOCAL:
            continue
        cod3 = f"{c['cod2']}.{c['adm3']}" if c["adm3"] else f"{c['cod2']}.{normalizar(c['nome'])}"
        score = (c["pop"],)
        if cod3 not in melhor_ppla3_por_cod3 or score > melhor_ppla3_por_cod3[cod3][0]:
            melhor_ppla3_por_cod3[cod3] = (score, c)

    for cod3, (_, c) in sorted(melhor_ppla3_por_cod3.items()):
        iso = c["iso"]
        capitais_features.append({
            "type": "Feature",
            "properties": {
                "id": f"cap_n3_{len(capitais_features)}",
                "nome": c["nome"],
                "regiao": c["nome"],
                "pais": nome_pais_oficial(iso),
                "nivel": 3,
                "capital": 4,
                "fonte": "geonames_ppla3",
            },
            "geometry": {"type": "Point", "coordinates": [c["lng"], c["lat"]]},
        })

    with open(ARQUIVO_CAPITAIS_SAIDA, "w", encoding="utf-8") as f_cap:
        json.dump({"type": "FeatureCollection", "features": capitais_features}, f_cap, ensure_ascii=False, separators=(",", ":"))

    resumo = {n: sum(1 for f in capitais_features if f["properties"]["nivel"] == n) for n in (0, 1, 2, 3)}
    print(
        f"Concluído: {len(capitais_features)} capitais salvas em {ARQUIVO_CAPITAIS_SAIDA} {resumo} | "
        f"{total_intrusos} rótulos intrusos (níveis 40..70) salvos em {ARQUIVO_INTRUSOS_SAIDA}.",
        flush=True,
    )


if __name__ == "__main__":
    executar()
