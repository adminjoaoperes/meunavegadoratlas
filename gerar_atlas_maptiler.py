import gzip
import json
import math
import os
import re
import time
import unicodedata
import urllib.parse
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed

import mapbox_vector_tile
from shapely.geometry import Point, shape
from shapely.ops import unary_union
from shapely.prepared import prep

MAPTILER_STYLE_URL = "https://api.maptiler.com/maps/01a236a5-c330-7750-ac7a-b7880efc4bfc/style.json?key=ioli7P5LedAxlBu2ayny"

# Polígonos fechados de países (Admin 0) para associação exata ponto-dentro-do-país (sem erro de distância na fronteira EUA-México)
GEOJSON_PAISES_URL = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_50m_admin_0_countries.geojson"

ARQUIVO_CAPITAIS_SAIDA = "capitais.geojson"
ARQUIVO_INTRUSOS_SAIDA = "rotulos_intrusos.json"
ARQUIVO_CACHE_WIKIDATA = "_cache_wikidata_capitais.json"
WIKIDATA_SPARQL_URL = "https://query.wikidata.org/sparql"

ESCADA_ADMIN_V4 = [30, 40, 50, 60, 61, 70]
MAX_WORKERS_TILES = 24

QIDS_MUNICIPIO = {
    "Q3184121", "Q484170", "Q2074737", "Q747074", "Q262166",
    "Q15284", "Q515", "Q3957", "Q13217644", "Q2555896", "Q3032114",
}

# Entidades geográficas que costumam vazar como state_label no Planet v4 (ex.: ilhotas da Baixa Califórnia)
QIDS_NAO_ADMINISTRATIVO = {
    "Q23442",    # ilha
    "Q207524",   # ilhota
    "Q1402592",  # arquipélago
    "Q8502",     # montanha
    "Q46831",    # cordilheira
    "Q23397",    # lago
    "Q4022",     # rio
    "Q39594",    # baía
    "Q185113",   # cabo / ponta
    "Q46169",    # parque nacional
    "Q473972",   # área protegida
}

PALAVRAS_INVALIDAS_CAP = {
    "o", "a", "os", "as", "um", "uma", "de", "do", "da", "dos", "das",
    "em", "no", "na", "nos", "nas", "seu", "sua", "the", "and", "of", "in",
    "sim", "nao", "não", "yes", "no", "ver", "see", "lista", "list",
}


def normalizar(texto):
    if not texto:
        return ""
    s = unicodedata.normalize("NFKD", str(texto)).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"\s*\([^)]*\)", "", s)
    s = re.sub(
        r"^(Wilaya|Provincia|Província|Province|Estado|Região|Región|Region|Région|Prefecture|Oblast|Distrito|Département|Departamento|Department|Governorate|County|Condado|Arrondissement|Município|Municipio)\s+(de\s+la|de\s+las|de\s+los|de|del|do|da|dos|das|des|du|of|d')?\s*",
        "",
        s,
        flags=re.IGNORECASE,
    )
    return re.sub(r"[^a-z0-9]", "", s.lower()).replace("k", "c").replace("y", "i")


def distancia_km(lat1, lng1, lat2, lng2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def baixar_bytes(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": "AtlasMundialSeculoXXI/33.0 (https://minjoaoperes.github.io)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        return gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw


def baixar_json(url, timeout=20):
    return json.loads(baixar_bytes(url, timeout=timeout).decode("utf-8"))


def tile_para_lnglat(x, y, z, px, py, extent=4096.0):
    n = 2.0 ** z
    tx = x + (px / extent)
    ty = y + (1.0 - (py / extent))
    lng = (tx / n) * 360.0 - 180.0
    lat_rad = math.atan(math.sinh(math.pi * (1.0 - 2.0 * (ty / n))))
    return round(lng, 5), round(math.degrees(lat_rad), 5)


def lnglat_para_tile(lng, lat, z):
    lat_rad = math.radians(max(-85.0511, min(85.0511, lat)))
    n = 2.0 ** z
    x = int((lng + 180.0) / 360.0 * n)
    y = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return max(0, min(int(n) - 1, x)), max(0, min(int(n) - 1, y))


def classificar_capital_tag_v4(cap_raw, cls_raw):
    cap_s = str(cap_raw or "").strip().lower()
    cls_s = str(cls_raw or "").strip().lower()
    if cap_s in ("2", "country", "national", "capital", "true", "yes", "1"):
        return "nacional"
    if cap_s in ("3", "4", "5", "6", "state", "province", "region", "admin1", "admin2", "subnational", "regional"):
        return "subnacional"
    if cls_s in ("city", "town"):
        return "cidade"
    return None


def normalizar_adm_level(adm_raw):
    if adm_raw is None:
        return None
    try:
        val = int(adm_raw)
        return val * 10 if val < 10 else val
    except Exception:
        return None


def carregar_poligonos_paises():
    """Carrega polígonos fechados de países para saber com 100% de precisão em qual país cada rótulo está."""
    print("Carregando polígonos fechados de países (Admin 0)...", flush=True)
    try:
        gj = baixar_json(GEOJSON_PAISES_URL, timeout=25)
        lista = []
        for feat in gj.get("features", []):
            props = feat.get("properties", {})
            iso = str(props.get("ISO_A2") or props.get("ISO_A2_EH") or "").upper().strip()
            if iso == "-99":
                iso = str(props.get("ISO_A2_EH") or "").upper().strip()
            nome_en = str(props.get("NAME") or props.get("ADMIN") or "").strip()
            shp = shape(feat["geometry"]).buffer(0)
            if not shp.is_empty:
                lista.append({
                    "iso": iso,
                    "nome_en": nome_en,
                    "prep": prep(shp.buffer(0.15)),  # margem costeira de ~15km para ilhas próximas
                    "geom": shp,
                })
        print(f"Polígonos Admin 0 carregados: {len(lista)} países.", flush=True)
        return lista
    except Exception as e:
        print(f"Aviso: falha ao carregar polígonos Admin 0 ({e}), usando fallback espacial.", flush=True)
        return []


def extrair_dados_planet_v4(style_url):
    print("Lendo style.json e identificando camadas da fonte 'v4'...", flush=True)
    estilo = baixar_json(style_url)
    parsed = urllib.parse.urlparse(style_url)
    api_key = urllib.parse.parse_qs(parsed.query).get("key", [""])[0]

    templates_por_source = {}
    for src_nome, src_def in estilo.get("sources", {}).items():
        if src_def.get("type") != "vector":
            continue
        if "tiles" in src_def:
            templates_por_source[src_nome] = src_def["tiles"][0]
        elif "url" in src_def:
            tj_url = src_def["url"]
            if api_key and "key=" not in tj_url:
                tj_url += ("&" if "?" in tj_url else "?") + f"key={api_key}"
            try:
                tj = baixar_json(tj_url)
                if tj.get("tiles"):
                    templates_por_source[src_nome] = tj["tiles"][0]
            except Exception:
                pass

    source_alvo = "v4" if "v4" in templates_por_source else next(iter(templates_por_source.keys()), None)
    if not source_alvo:
        raise RuntimeError("Nenhuma fonte vetorial encontrada no style.json.")

    source_layers_pontos = {"country_label", "state_label", "place_label", "place"}
    template = templates_por_source[source_alvo]

    paises_n0 = []
    subdivisoes_brutas = []
    capitais_nativas_v4 = []
    vistos = set()
    vistos_cap_v4 = set()
    pontos_terrestres = []

    def baixar_e_decodificar_tile(args):
        z, x, y = args
        url_t = template.replace("{z}", str(z)).replace("{x}", str(x)).replace("{y}", str(y))
        try:
            raw = baixar_bytes(url_t, timeout=10)
            if not raw:
                return z, x, y, None
            return z, x, y, mapbox_vector_tile.decode(raw)
        except Exception:
            return z, x, y, None

    def processar_decoded(z, x, y, decoded):
        if not decoded:
            return
        for sl_nome, ldata in decoded.items():
            if sl_nome not in source_layers_pontos:
                continue

            extent = float(ldata.get("extent", 4096))
            for feat in ldata.get("features", []):
                geom = feat.get("geometry", {})
                if geom.get("type") != "Point":
                    continue
                props = feat.get("properties", {})

                nome_pt = str(
                    props.get("name:pt")
                    or props.get("name_pt")
                    or props.get("name")
                    or props.get("name:en")
                    or ""
                ).strip()
                nome_orig = str(props.get("name") or props.get("name:en") or nome_pt).strip()
                if not nome_pt:
                    continue

                lng, lat = tile_para_lnglat(x, y, z, geom["coordinates"][0], geom["coordinates"][1], extent)
                pontos_terrestres.append((lng, lat))

                iso_pais = str(
                    props.get("iso_a2")
                    or props.get("iso3166_1_alpha_2")
                    or props.get("country")
                    or ""
                ).upper().strip()

                tipo_cap_v4 = classificar_capital_tag_v4(props.get("capital"), props.get("class"))
                if tipo_cap_v4 is not None:
                    chave_cv4 = (tipo_cap_v4, normalizar(nome_pt), round(lat, 2), round(lng, 2))
                    if chave_cv4 not in vistos_cap_v4:
                        vistos_cap_v4.add(chave_cv4)
                        capitais_nativas_v4.append({
                            "nome": nome_pt,
                            "nome_orig": nome_orig,
                            "iso_pais": iso_pais,
                            "tipo_cap": tipo_cap_v4,
                            "lat": lat,
                            "lng": lng,
                        })

                adm_level = normalizar_adm_level(props.get("admin_level"))
                cls = str(props.get("class") or "").lower()
                if adm_level is None and (sl_nome == "country_label" or cls == "country"):
                    adm_level = 20

                if adm_level is None:
                    continue
                if adm_level != 20 and adm_level not in ESCADA_ADMIN_V4:
                    continue
                if z == 4 and adm_level > 40:
                    continue
                if z > 4 and adm_level == 20:
                    continue

                chave = (adm_level, normalizar(nome_pt), round(lat, 1), round(lng, 1))
                if chave in vistos:
                    continue
                vistos.add(chave)

                item = {
                    "nome": nome_pt,
                    "nome_orig": nome_orig,
                    "iso_pais": iso_pais,
                    "adm_level": adm_level,
                    "lat": lat,
                    "lng": lng,
                }
                if adm_level == 20:
                    paises_n0.append(item)
                else:
                    subdivisoes_brutas.append(item)

    def executar_lote_paralelo(coords_tiles, desc):
        print(f"{desc} ({len(coords_tiles)} tiles)...", flush=True)
        with ThreadPoolExecutor(max_workers=MAX_WORKERS_TILES) as pool:
            futuros = [pool.submit(baixar_e_decodificar_tile, c) for c in coords_tiles]
            for fut in as_completed(futuros):
                z, x, y, decoded = fut.result()
                processar_decoded(z, x, y, decoded)

    for z in (4, 6):
        total = 2 ** z
        lote = [(z, x, y) for x in range(total) for y in range(total)]
        executar_lote_paralelo(lote, f"Extraindo tiles globais no zoom {z}")

    for z_alvo in (8, 9):
        n_max = (2 ** z_alvo) - 1
        tiles_alvo = set()
        for lng, lat in pontos_terrestres:
            tx, ty = lnglat_para_tile(lng, lat, z_alvo)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    nx = max(0, min(n_max, tx + dx))
                    ny = max(0, min(n_max, ty + dy))
                    tiles_alvo.add((z_alvo, nx, ny))

        executar_lote_paralelo(sorted(tiles_alvo), f"Extraindo tiles terrestres no zoom {z_alvo}")

    print(
        f"Extração v4 concluída (zooms 4, 6, 8, 9): {len(paises_n0)} países (20) | {len(subdivisoes_brutas)} regiões (30..70) | "
        f"{len(capitais_nativas_v4)} cidades/capitais nativas.",
        flush=True,
    )
    return paises_n0, subdivisoes_brutas, capitais_nativas_v4


def buscar_capital_no_maptiler_v4(reg, capitais_nativas_v4, eh_pais):
    nome_reg_norm = normalizar(reg["nome"])
    nome_orig_norm = normalizar(reg.get("nome_orig", ""))
    melhor = None
    melhor_score = None

    for c in capitais_nativas_v4:
        if reg["iso_pais"] and c["iso_pais"] and reg["iso_pais"] != c["iso_pais"]:
            continue

        d = distancia_km(reg["lat"], reg["lng"], c["lat"], c["lng"])
        if eh_pais:
            if c["tipo_cap"] != "nacional" or d > 1500.0:
                continue
            score = (0, d)
        else:
            if c["tipo_cap"] == "nacional":
                continue
            nome_c_norm = normalizar(c["nome"])
            eh_homonima = nome_c_norm in (nome_reg_norm, nome_orig_norm) and nome_c_norm != ""
            eh_sub_tag = c["tipo_cap"] == "subnacional"

            if not eh_sub_tag and not eh_homonima:
                continue
            if d > 250.0:
                continue
            prio = 0 if (eh_sub_tag and eh_homonima) else (1 if eh_sub_tag else 2)
            score = (prio, d)

        if melhor_score is None or score < melhor_score:
            melhor_score = score
            melhor = {
                "tem_capital": True,
                "eh_municipio": False,
                "eh_intruso_geografico": False,
                "capital_nome": c["nome"],
                "lat": c["lat"],
                "lng": c["lng"],
                "fonte": "maptiler_v4",
            }
    return melhor


def consultar_wikidata_sparql(query):
    url = f"{WIKIDATA_SPARQL_URL}?format=json&query={urllib.parse.quote(query)}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "AtlasMundialSeculoXXI/33.0 (https://minjoaoperes.github.io)",
            "Accept": "application/sparql-results+json",
        },
    )
    for tentativa in range(3):
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            time.sleep(1.2 * (tentativa + 1))
    return None


def consultar_wikidata_bilingue(reg, nome_pais_pt, nome_pais_en, eh_pais):
    termos = []
    if eh_pais:
        termos.append(("pt", reg["nome"]))
        if reg.get("nome_orig") and reg["nome_orig"] != reg["nome"]:
            termos.append(("en", reg["nome_orig"]))
    else:
        if nome_pais_pt:
            termos.append(("pt", f"{reg['nome']} {nome_pais_pt}".strip()))
        if reg.get("nome_orig") and nome_pais_en:
            termos.append(("en", f"{reg['nome_orig']} {nome_pais_en}".strip()))
        if nome_pais_en:
            termos.append(("en", f"{reg['nome']} {nome_pais_en}".strip()))
        termos.append(("pt", reg["nome"]))

    qids = []
    vistos_q = set()
    for lang, termo in termos:
        url_api = (
            f"https://www.wikidata.org/w/api.php?action=wbsearchentities&format=json&language={lang}&uselang=pt"
            f"&limit=4&search={urllib.parse.quote(termo)}"
        )
        try:
            req = urllib.request.Request(url_api, headers={"User-Agent": "AtlasMundialSeculoXXI/33.0"})
            with urllib.request.urlopen(req, timeout=12) as resp:
                data_s = json.loads(resp.read().decode("utf-8"))
            for item in data_s.get("search", []):
                qid = item.get("id")
                if qid and qid not in vistos_q:
                    vistos_q.add(qid)
                    qids.append(qid)
        except Exception:
            pass
        if len(qids) >= 5:
            break

    if not qids:
        return {"tem_capital": False, "eh_municipio": False, "eh_intruso_geografico": False}

    valores_qid = " ".join(f"wd:{q}" for q in qids[:6])
    sparql = f"""
    SELECT ?item ?capitalLabel ?coord ?instancia WHERE {{
      VALUES ?item {{ {valores_qid} }}
      OPTIONAL {{ ?item wdt:P31 ?instancia . }}
      OPTIONAL {{
        ?item wdt:P36 ?capital .
        ?capital wdt:P625 ?coord .
      }}
      SERVICE wikibase:label {{ bd:serviceParam wikibase:language "pt,pt-br,en,es,fr". }}
    }}
    """
    dados_sparql = consultar_wikidata_sparql(sparql)
    resultado = {"tem_capital": False, "eh_municipio": False, "eh_intruso_geografico": False}

    if dados_sparql:
        bindings = dados_sparql.get("results", {}).get("bindings", [])
        instancias = {
            b["instancia"]["value"].rsplit("/", 1)[-1]
            for b in bindings
            if "instancia" in b
        }
        if instancias & QIDS_MUNICIPIO:
            resultado["eh_municipio"] = True

        # Detecta se o rótulo do v4 é na verdade uma ilhota/acidente geográfico sem governo (ex.: Islote La Lobera)
        if not eh_pais and (instancias & QIDS_NAO_ADMINISTRATIVO) and not any("capitalLabel" in b for b in bindings):
            resultado["eh_intruso_geografico"] = True

        for b in bindings:
            if "capitalLabel" in b and "coord" in b:
                cap_nome = b["capitalLabel"]["value"]
                m = re.search(r"Point\(([-\d\.]+)\s+([-\d\.]+)\)", b["coord"]["value"])
                if m and not re.match(r"^Q\d+$", cap_nome):
                    lat_c = round(float(m.group(2)), 5)
                    lng_c = round(float(m.group(1)), 5)
                    max_dist = 2500.0 if eh_pais else 950.0
                    if distancia_km(reg["lat"], reg["lng"], lat_c, lng_c) <= max_dist:
                        resultado["tem_capital"] = True
                        resultado["eh_intruso_geografico"] = False
                        resultado["capital_nome"] = cap_nome
                        resultado["lng"] = lng_c
                        resultado["lat"] = lat_c
                        resultado["fonte"] = "wikidata"
                        break
    time.sleep(0.06)
    return resultado


def geocodificar_cidade_web(nome_cidade, nome_pais, lat_ref, lng_ref, eh_pais=False):
    q = f"{nome_cidade}, {nome_pais}".strip(", ") if not eh_pais else nome_cidade
    url = (
        "https://nominatim.openstreetmap.org/search?format=json&limit=3&accept-language=pt"
        f"&q={urllib.parse.quote(q)}"
    )
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "AtlasMundialSeculoXXI/33.0 (https://minjoaoperes.github.io)"})
        with urllib.request.urlopen(req, timeout=12) as resp:
            itens = json.loads(resp.read().decode("utf-8"))
        melhor_coord = None
        menor_d = 999999.0
        limite_km = 2500.0 if eh_pais else 800.0
        for it in itens:
            lat_c = round(float(it["lat"]), 5)
            lng_c = round(float(it["lon"]), 5)
            d = distancia_km(lat_ref, lng_ref, lat_c, lng_c)
            if d < menor_d and d <= limite_km:
                menor_d = d
                melhor_coord = (lat_c, lng_c)
        time.sleep(0.25)
        return melhor_coord
    except Exception:
        return None


def pesquisar_capital_na_web(reg, nome_pais_pt, nome_pais_en, eh_pais):
    consultas = []
    if eh_pais:
        consultas.append(("pt", reg["nome"]))
        if reg.get("nome_orig"):
            consultas.append(("en", reg["nome_orig"]))
    else:
        if nome_pais_pt:
            consultas.append(("pt", f"{reg['nome']} {nome_pais_pt}".strip()))
        if reg.get("nome_orig") and nome_pais_en:
            consultas.append(("en", f"{reg['nome_orig']} {nome_pais_en}".strip()))
        if nome_pais_en:
            consultas.append(("en", f"{reg['nome']} {nome_pais_en}".strip()))

    for lang, termo in consultas:
        url_search = (
            f"https://{lang}.wikipedia.org/w/api.php?action=query&list=search&srlimit=1&format=json"
            f"&srsearch={urllib.parse.quote(termo)}"
        )
        try:
            req = urllib.request.Request(url_search, headers={"User-Agent": "AtlasMundialSeculoXXI/33.0"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                dados = json.loads(resp.read().decode("utf-8"))
            hits = dados.get("query", {}).get("search", [])
            if not hits:
                continue
            titulo = hits[0].get("title", "")
            if not titulo:
                continue

            url_wiki = (
                f"https://{lang}.wikipedia.org/w/api.php?action=query&prop=revisions&rvprop=content&rvsection=0&format=json"
                f"&titles={urllib.parse.quote(titulo)}"
            )
            req_w = urllib.request.Request(url_wiki, headers={"User-Agent": "AtlasMundialSeculoXXI/33.0"})
            with urllib.request.urlopen(req_w, timeout=10) as resp_w:
                dw = json.loads(resp_w.read().decode("utf-8"))
            pages = dw.get("query", {}).get("pages", {})
            wikitext = ""
            for pdata in pages.values():
                revs = pdata.get("revisions", [])
                if revs:
                    wikitext = revs[0].get("*", "")
                    break

            m_box = re.search(
                r"\|\s*(?:capital|sede|chef-lieu|administrative_center|seat)\s*=\s*(?:\[\[([^\]\|]+)|([A-ZÀ-Ú][^\n\|<\{]{2,35}))",
                wikitext,
                flags=re.IGNORECASE,
            )
            candidato = None
            if m_box:
                candidato = (m_box.group(1) or m_box.group(2) or "").strip(" []'\".,;()")
                candidato = re.sub(r"\s*\([^)]*\)", "", candidato).strip()

            if not candidato:
                url_sum = f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/" + urllib.parse.quote(titulo.replace(" ", "_"))
                req_s = urllib.request.Request(url_sum, headers={"User-Agent": "AtlasMundialSeculoXXI/33.0"})
                with urllib.request.urlopen(req_s, timeout=10) as resp_s:
                    resumo = json.loads(resp_s.read().decode("utf-8"))
                texto = resumo.get("extract") or ""
                m_txt = re.search(
                    r"(?:capital|sede|chef-lieu|headquarters|administrative\s+centre|seat)\s+(?:is|é|em|in|:)\s+([A-ZÀ-Ú][a-zà-ÿA-ZÀ-Ú\-]{2,28}(?:\s+[A-ZÀ-Úa-zà-ÿ\-]{2,24})?)",
                    texto,
                )
                if m_txt:
                    candidato = m_txt.group(1).strip(" .,;()")

            if candidato and candidato.lower() not in PALAVRAS_INVALIDAS_CAP and len(candidato) >= 3:
                pais_geo = nome_pais_en or nome_pais_pt
                coords = geocodificar_cidade_web(candidato, pais_geo, reg["lat"], reg["lng"], eh_pais=eh_pais)
                if coords:
                    return {
                        "tem_capital": True,
                        "eh_municipio": False,
                        "eh_intruso_geografico": False,
                        "capital_nome": candidato,
                        "lat": coords[0],
                        "lng": coords[1],
                        "fonte": f"web_{lang}",
                    }
        except Exception:
            continue
    return None


def resolver_capital_completa(reg, nome_pais_pt, nome_pais_en, eh_pais, capitais_nativas_v4, cache_wd):
    chave = f"{'P' if eh_pais else 'S'}|{normalizar(reg['nome'])}|{normalizar(nome_pais_pt or nome_pais_en)}"
    if chave in cache_wd and cache_wd[chave].get("tem_capital"):
        return cache_wd[chave]

    res_v4 = buscar_capital_no_maptiler_v4(reg, capitais_nativas_v4, eh_pais)
    if res_v4 and res_v4.get("tem_capital"):
        cache_wd[chave] = res_v4
        return res_v4

    resultado = consultar_wikidata_bilingue(reg, nome_pais_pt, nome_pais_en, eh_pais)

    if not resultado["tem_capital"] and not resultado["eh_municipio"] and not resultado["eh_intruso_geografico"]:
        res_web = pesquisar_capital_na_web(reg, nome_pais_pt, nome_pais_en, eh_pais)
        if res_web and res_web.get("tem_capital"):
            resultado = res_web

    cache_wd[chave] = resultado
    return resultado


def gerar_capitais_em_cascata_dinamica():
    poligonos_paises = carregar_poligonos_paises()
    paises_n0, subdivisoes_brutas, capitais_nativas_v4 = extrair_dados_planet_v4(MAPTILER_STYLE_URL)

    cache_wd = {}
    if os.path.exists(ARQUIVO_CACHE_WIKIDATA):
        try:
            with open(ARQUIVO_CACHE_WIKIDATA, "r", encoding="utf-8") as f:
                cache_wd = json.load(f)
        except Exception:
            cache_wd = {}

    # Vincula cada país do v4 ao seu polígono Admin 0 real (por ISO ou ponto dentro do polígono)
    pais_v4_por_iso = {p["iso_pais"]: p for p in paises_n0 if p["iso_pais"]}
    for poly in poligonos_paises:
        iso = poly["iso"]
        if iso in pais_v4_por_iso:
            poly["nome_pt"] = pais_v4_por_iso[iso]["nome"]
        else:
            poly["nome_pt"] = poly["nome_en"]
            for p in paises_n0:
                if poly["prep"].contains(Point(p["lng"], p["lat"])):
                    poly["nome_pt"] = p["nome"]
                    if not p["iso_pais"] and iso:
                        p["iso_pais"] = iso
                    break

    def associar_pais_exato(sub):
        # 1) Primeiro testa ponto dentro do polígono real do país (elimina erro de fronteira EUA-México)
        pt = Point(sub["lng"], sub["lat"])
        for poly in poligonos_paises:
            if poly["prep"].contains(pt):
                if not sub["iso_pais"] and poly["iso"]:
                    sub["iso_pais"] = poly["iso"]
                return poly["nome_pt"], poly["nome_en"]

        # 2) Fallback por ISO
        if sub["iso_pais"] and sub["iso_pais"] in pais_v4_por_iso:
            p = pais_v4_por_iso[sub["iso_pais"]]
            return p["nome"], p.get("nome_orig", p["nome"])

        # 3) Fallback por distância
        melhor_pt, melhor_en = "", ""
        menor_d = 999999.0
        for p in paises_n0:
            d = distancia_km(sub["lat"], sub["lng"], p["lat"], p["lng"])
            if d < menor_d:
                menor_d = d
                melhor_pt = p["nome"]
                melhor_en = p.get("nome_orig", p["nome"])
        return melhor_pt, melhor_en

    arvore_pais = defaultdict(lambda: {"nome_en": "", "niveis": defaultdict(list)})
    for sub in subdivisoes_brutas:
        nome_pt, nome_en = associar_pais_exato(sub)
        if nome_pt:
            arvore_pais[nome_pt]["nome_en"] = nome_en or nome_pt
            arvore_pais[nome_pt]["niveis"][sub["adm_level"]].append(sub)

    capitais_features = []
    vistos_cap = set()
    intrusos_por_level = defaultdict(set)

    # 1. Nível 0: Países (admin_level 20)
    for p in paises_n0:
        info = resolver_capital_completa(p, "", "", eh_pais=True, capitais_nativas_v4=capitais_nativas_v4, cache_wd=cache_wd)
        if not info.get("tem_capital"):
            continue
        chave = (0, normalizar(p["nome"]), normalizar(info["capital_nome"]))
        if chave in vistos_cap:
            continue
        vistos_cap.add(chave)
        capitais_features.append({
            "type": "Feature",
            "properties": {
                "id": f"cap_n0_{len(capitais_features)}",
                "nome": info["capital_nome"],
                "regiao": p["nome"],
                "pais": p["nome"],
                "admin_level_origem": 20,
                "nivel": 0,
                "capital": 1,
                "fonte": info.get("fonte", ""),
            },
            "geometry": {"type": "Point", "coordinates": [info["lng"], info["lat"]]},
        })

    # 2. Cascata dinâmica por país (30 -> 40 -> 50 -> 60 -> 61 -> 70)
    for nome_pais_pt, dados_pais in sorted(arvore_pais.items()):
        nome_pais_en = dados_pais["nome_en"]
        niveis_dict = dados_pais["niveis"]
        proximo_nivel_logico = 1

        for adm_lvl in ESCADA_ADMIN_V4:
            if proximo_nivel_logico > 3:
                break

            candidatos = niveis_dict.get(adm_lvl, [])
            if not candidatos:
                continue

            if proximo_nivel_logico == 3 and len(candidatos) > 150:
                print(f"[{nome_pais_pt}] admin_level {adm_lvl} ignorado no Nível 3 (malha municipal: {len(candidatos)} itens).", flush=True)
                continue

            # Testa até 15 regiões na amostra para evitar falso negativo quando os primeiros itens são ilhotas intrusas
            amostra = candidatos[:15]
            capitais_encontradas_amostra = 0
            municipios_amostra = 0

            for reg in amostra:
                info = resolver_capital_completa(reg, nome_pais_pt, nome_pais_en, eh_pais=False, capitais_nativas_v4=capitais_nativas_v4, cache_wd=cache_wd)
                if info.get("eh_municipio"):
                    municipios_amostra += 1
                if info.get("tem_capital"):
                    capitais_encontradas_amostra += 1

            if capitais_encontradas_amostra == 0:
                print(
                    f"[{nome_pais_pt}] admin_level {adm_lvl} sem capitais (apenas região) -> avançando para o próximo sem alterar Nível {proximo_nivel_logico}.",
                    flush=True,
                )
                continue

            if proximo_nivel_logico == 3 and municipios_amostra >= max(1, len(amostra) // 2):
                print(f"[{nome_pais_pt}] admin_level {adm_lvl} coincide com municípios -> Nível 3 bloqueado.", flush=True)
                break

            nivel_atribuido = proximo_nivel_logico
            print(
                f"[{nome_pais_pt}] admin_level {adm_lvl} legitimado como REAL NÍVEL {nivel_atribuido} ({len(candidatos)} regiões).",
                flush=True,
            )

            # Deduplica múltiplos rótulos que apontam para a mesma capital oficial dentro do mesmo nível
            por_capital_oficial = defaultdict(list)
            for reg in candidatos:
                info = resolver_capital_completa(reg, nome_pais_pt, nome_pais_en, eh_pais=False, capitais_nativas_v4=capitais_nativas_v4, cache_wd=cache_wd)

                # Marca como intruso se for acidente geográfico sem sede (ex.: Islote La Lobera em Baja California Sur)
                if info.get("eh_intruso_geografico"):
                    intrusos_por_level[str(adm_lvl)].add(reg["nome"])
                    if reg.get("nome_orig"):
                        intrusos_por_level[str(adm_lvl)].add(reg["nome_orig"])
                    continue

                if nivel_atribuido == 3 and info.get("eh_municipio"):
                    continue
                if not info.get("tem_capital"):
                    continue

                chave_cap_unica = (normalizar(nome_pais_pt), normalizar(info["capital_nome"]))
                por_capital_oficial[chave_cap_unica].append((reg, info))

            # Se dois rótulos no mesmo nível resolveram para a MESMA capital (ex.: "Baja California Sur" e "Isla Choyita" -> La Paz),
            # mantém o titular cujo nome bate com o da região administrativa e marca o outro como intruso!
            for chave_cap_unica, pares in por_capital_oficial.items():
                pares.sort(key=lambda par: (0 if normalizar(par[0]["nome"]) in chave_cap_unica else 1, len(par[0]["nome"])))
                reg_titular, info_titular = pares[0]

                for reg_intruso, _ in pares[1:]:
                    intrusos_por_level[str(adm_lvl)].add(reg_intruso["nome"])
                    if reg_intruso.get("nome_orig"):
                        intrusos_por_level[str(adm_lvl)].add(reg_intruso["nome_orig"])

                cap_nome = info_titular["capital_nome"]
                chave = (nivel_atribuido, normalizar(nome_pais_pt), normalizar(reg_titular["nome"]), normalizar(cap_nome))
                if chave in vistos_cap:
                    continue
                vistos_cap.add(chave)

                capitais_features.append({
                    "type": "Feature",
                    "properties": {
                        "id": f"cap_n{nivel_atribuido}_{len(capitais_features)}",
                        "nome": cap_nome,
                        "regiao": reg_titular["nome"],
                        "pais": nome_pais_pt,
                        "admin_level_origem": adm_lvl,
                        "nivel": nivel_atribuido,
                        "capital": nivel_atribuido + 1,
                        "fonte": info_titular.get("fonte", ""),
                    },
                    "geometry": {"type": "Point", "coordinates": [info_titular["lng"], info_titular["lat"]]},
                })

            proximo_nivel_logico += 1

    with open(ARQUIVO_CACHE_WIKIDATA, "w", encoding="utf-8") as f_wd:
        json.dump(cache_wd, f_wd, ensure_ascii=False)

    saida_intrusos = {lvl: sorted(nomes) for lvl, nomes in intrusos_por_level.items()}
    with open(ARQUIVO_INTRUSOS_SAIDA, "w", encoding="utf-8") as f_int:
        json.dump(saida_intrusos, f_int, ensure_ascii=False, indent=2)

    with open(ARQUIVO_CAPITAIS_SAIDA, "w", encoding="utf-8") as f_cap:
        json.dump({"type": "FeatureCollection", "features": capitais_features}, f_cap, ensure_ascii=False, separators=(",", ":"))

    total_intrusos = sum(len(v) for v in saida_intrusos.values())
    resumo = {n: sum(1 for f in capitais_features if f["properties"]["nivel"] == n) for n in (0, 1, 2, 3)}
    print(
        f"Concluído: {len(capitais_features)} capitais salvas em {ARQUIVO_CAPITAIS_SAIDA} {resumo} | "
        f"{total_intrusos} rótulos intrusos salvos em {ARQUIVO_INTRUSOS_SAIDA}.",
        flush=True,
    )


if __name__ == "__main__":
    gerar_capitais_em_cascata_dinamica()