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

QIDS_NAO_ADMINISTRATIVO = {
    "Q23442", "Q207524", "Q1402592", "Q8502", "Q46831",
    "Q23397", "Q4022", "Q39594", "Q185113", "Q46169", "Q473972",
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
        r"^(Wilaya|Provincia|Província|Province|Estado|Região|Región|Region|Région|Prefecture|Oblast|Distrito|Département|Departamento|Department|Governorate|County|Condado|Arrondissement|Município|Municipio|Voivodeship|Krai|Okrug|Canton|Cantão|Comunidade|Comunidad|Regierungsbezirk|Land|Bundesland)\s+(de\s+la|de\s+las|de\s+los|de|del|do|da|dos|das|des|du|of|d')?\s*",
        "",
        s,
        flags=re.IGNORECASE,
    )
    return re.sub(r"[^a-z0-9]", "", s.lower()).replace("k", "c").replace("y", "i")


def baixar_bytes(url, timeout=15):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "AtlasMundialSeculoXXI/35.0 (https://minjoaoperes.github.io)"},
    )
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
                    "prep": prep(shp.buffer(0.15)),
                    "geom": shp,
                })
        print(f"Polígonos Admin 0 carregados: {len(lista)} países.", flush=True)
        return lista
    except Exception as e:
        print(f"Aviso: falha ao carregar polígonos Admin 0 ({e}).", flush=True)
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
    source_layers_polys = {"boundary", "administrative"}
    template = templates_por_source[source_alvo]

    paises_n0 = []
    subdivisoes_brutas = []
    capitais_nativas_v4 = []
    poligonos_v4_por_level = defaultdict(lambda: defaultdict(list))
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
            eh_layer_ponto = sl_nome in source_layers_pontos
            eh_layer_poly = sl_nome in source_layers_polys
            if not eh_layer_ponto and not eh_layer_poly:
                continue

            extent = float(ldata.get("extent", 4096))
            for feat in ldata.get("features", []):
                geom = feat.get("geometry", {})
                gtype = geom.get("type")
                props = feat.get("properties", {})

                if gtype in ("Polygon", "MultiPolygon") and eh_layer_poly:
                    adm_p = normalizar_adm_level(props.get("admin_level"))
                    if adm_p in ([20] + ESCADA_ADMIN_V4):
                        nome_p = str(
                            props.get("name:pt")
                            or props.get("name_pt")
                            or props.get("name")
                            or props.get("iso_a2")
                            or ""
                        ).strip()
                        chave_poly = normalizar(nome_p)
                        if chave_poly:
                            coords = geom.get("coordinates", [])
                            if gtype == "Polygon":
                                geo_dict = {
                                    "type": "Polygon",
                                    "coordinates": [
                                        [list(tile_para_lnglat(x, y, z, pt[0], pt[1], extent)) for pt in anel]
                                        for anel in coords
                                    ],
                                }
                            else:
                                geo_dict = {
                                    "type": "MultiPolygon",
                                    "coordinates": [
                                        [
                                            [list(tile_para_lnglat(x, y, z, pt[0], pt[1], extent)) for pt in anel]
                                            for anel in poly
                                        ]
                                        for poly in coords
                                    ],
                                }
                            try:
                                shp = shape(geo_dict).buffer(0)
                                if not shp.is_empty:
                                    poligonos_v4_por_level[adm_p][chave_poly].append(shp)
                            except Exception:
                                pass
                    continue

                if gtype != "Point" or not eh_layer_ponto:
                    continue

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

                chave = (adm_level, normalizar(nome_pt), round(lat, 2), round(lng, 2))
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
        f"Extração v4 concluída (zooms 4, 6, 8, 9): {len(paises_n0)} países (20) | {len(subdivisoes_brutas)} regiões (30..70).",
        flush=True,
    )
    return paises_n0, subdivisoes_brutas, capitais_nativas_v4, poligonos_v4_por_level


def preparar_fronteiras_por_level(poligonos_v4_por_level):
    preparados = defaultdict(list)
    for adm_lvl, grupos in poligonos_v4_por_level.items():
        for chave_nome, lista_geoms in grupos.items():
            try:
                geom_unida = unary_union([g for g in lista_geoms if not g.is_empty])
                if not geom_unida.is_empty:
                    preparados[adm_lvl].append({
                        "nome_norm": chave_nome,
                        "prep": prep(geom_unida),
                    })
            except Exception:
                continue
    return preparados


def selecionar_titular_da_fronteira(candidatos, nome_fronteira_norm=""):
    """Dentro de uma mesma fronteira (ou para uma mesma capital), prevalece apenas 1 titular."""
    def chave_prioridade(par):
        reg, info = par
        norms = {normalizar(reg.get("nome", "")), normalizar(reg.get("nome_orig", ""))}
        cap_norm = normalizar(info.get("capital_nome", "")) if info else ""
        bate_fronteira = 0 if (nome_fronteira_norm and nome_fronteira_norm in norms) else 1
        bate_capital = 0 if (cap_norm and cap_norm in norms) else 1
        tem_capital = 0 if (info and info.get("tem_capital")) else 1
        return (bate_fronteira, bate_capital, tem_capital, len(reg.get("nome", "")))

    ordenados = sorted(candidatos, key=chave_prioridade)
    return ordenados[0], ordenados[1:]


def consultar_wikidata_sparql(query):
    url = f"{WIKIDATA_SPARQL_URL}?format=json&query={urllib.parse.quote(query)}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "AtlasMundialSeculoXXI/35.0 (https://minjoaoperes.github.io)",
            "Accept": "application/sparql-results+json",
        },
    )
    for tentativa in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            time.sleep(1.5 * (tentativa + 1))
    return None


def baixar_tabela_wikidata_pais(iso_pais, cache_wd):
    iso = (iso_pais or "").upper().strip()
    if not iso or len(iso) != 2:
        return {}

    chave_pais = f"TABELA_PAIS|{iso}"
    if chave_pais in cache_wd and isinstance(cache_wd[chave_pais], dict) and len(cache_wd[chave_pais]) > 0:
        return cache_wd[chave_pais]

    sparql = f"""
    SELECT DISTINCT ?subLabel ?subAlt ?capLabel ?coord ?instancia WHERE {{
      ?pais wdt:P297 "{iso}" .
      ?sub wdt:P17 ?pais ;
           wdt:P36 ?cap .
      ?cap wdt:P625 ?coord .
      OPTIONAL {{ ?sub wdt:P31 ?instancia . }}
      OPTIONAL {{ ?sub skos:altLabel ?subAlt . FILTER(LANG(?subAlt) IN ("pt", "en", "es", "fr")) }}
      SERVICE wikibase:label {{ bd:serviceParam wikibase:language "pt,pt-br,en,es,fr,de,it". }}
    }}
    LIMIT 600
    """
    dados = consultar_wikidata_sparql(sparql)
    mapa = {}
    if dados:
        instancias_por_sub = defaultdict(set)
        for b in dados.get("results", {}).get("bindings", []):
            sub_lbl = b.get("subLabel", {}).get("value", "")
            if sub_lbl and "instancia" in b:
                qid_inst = b["instancia"]["value"].rsplit("/", 1)[-1]
                instancias_por_sub[normalizar(sub_lbl)].add(qid_inst)

        for b in dados.get("results", {}).get("bindings", []):
            sub_lbl = b.get("subLabel", {}).get("value", "")
            cap_lbl = b.get("capLabel", {}).get("value", "")
            coord_str = b.get("coord", {}).get("value", "")
            if not sub_lbl or not cap_lbl or not coord_str:
                continue
            if re.match(r"^Q\d+$", sub_lbl) or re.match(r"^Q\d+$", cap_lbl):
                continue

            m = re.search(r"Point\(([-\d\.]+)\s+([-\d\.]+)\)", coord_str)
            if not m:
                continue

            norm_sub = normalizar(sub_lbl)
            eh_mun = bool(instancias_por_sub.get(norm_sub, set()) & QIDS_MUNICIPIO)
            registro = {
                "capital_nome": cap_lbl,
                "lng": round(float(m.group(1)), 5),
                "lat": round(float(m.group(2)), 5),
                "eh_municipio": eh_mun,
                "fonte": "wikidata_pais",
            }
            if norm_sub and norm_sub not in mapa:
                mapa[norm_sub] = registro

            alt_lbl = b.get("subAlt", {}).get("value", "")
            if alt_lbl:
                norm_alt = normalizar(alt_lbl)
                if norm_alt and norm_alt not in mapa:
                    mapa[norm_alt] = registro

    if mapa:
        cache_wd[chave_pais] = mapa
    time.sleep(0.15)
    return mapa


def buscar_capital_no_maptiler_v4(reg, capitais_nativas_v4, eh_pais):
    nome_reg_norm = normalizar(reg["nome"])
    nome_orig_norm = normalizar(reg.get("nome_orig", ""))

    for c in capitais_nativas_v4:
        if eh_pais:
            if c["tipo_cap"] == "nacional":
                return {
                    "tem_capital": True,
                    "eh_municipio": False,
                    "eh_intruso_geografico": False,
                    "capital_nome": c["nome"],
                    "lat": c["lat"],
                    "lng": c["lng"],
                    "fonte": "maptiler_v4",
                }
        else:
            if c["tipo_cap"] == "nacional":
                continue
            nome_c_norm = normalizar(c["nome"])
            eh_homonima = nome_c_norm in (nome_reg_norm, nome_orig_norm) and nome_c_norm != ""
            if c["tipo_cap"] == "subnacional" or eh_homonima:
                return {
                    "tem_capital": True,
                    "eh_municipio": False,
                    "eh_intruso_geografico": False,
                    "capital_nome": c["nome"],
                    "lat": c["lat"],
                    "lng": c["lng"],
                    "fonte": "maptiler_v4",
                }
    return None


def geocodificar_cidade_web(nome_cidade, nome_pais, eh_pais=False):
    q = f"{nome_cidade}, {nome_pais}".strip(", ") if not eh_pais else nome_cidade
    url = (
        "https://nominatim.openstreetmap.org/search?format=json&limit=1&accept-language=pt"
        f"&q={urllib.parse.quote(q)}"
    )
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "AtlasMundialSeculoXXI/35.0 (https://minjoaoperes.github.io)"},
        )
        with urllib.request.urlopen(req, timeout=12) as resp:
            itens = json.loads(resp.read().decode("utf-8"))
        if itens:
            return round(float(itens[0]["lat"]), 5), round(float(itens[0]["lon"]), 5)
        time.sleep(0.25)
    except Exception:
        return None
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
            req = urllib.request.Request(url_search, headers={"User-Agent": "AtlasMundialSeculoXXI/35.0"})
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
            req_w = urllib.request.Request(url_wiki, headers={"User-Agent": "AtlasMundialSeculoXXI/35.0"})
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
                req_s = urllib.request.Request(url_sum, headers={"User-Agent": "AtlasMundialSeculoXXI/35.0"})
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
                coords = geocodificar_cidade_web(candidato, pais_geo, eh_pais=eh_pais)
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


def resolver_capital_completa(reg, nome_pais_pt, nome_pais_en, tabela_wd_pais, eh_pais, capitais_nativas_v4, cache_wd):
    if not eh_pais and tabela_wd_pais:
        for cand_nome in (reg["nome"], reg.get("nome_orig", "")):
            norm = normalizar(cand_nome)
            if norm and norm in tabela_wd_pais:
                hit = tabela_wd_pais[norm]
                return {
                    "tem_capital": True,
                    "eh_municipio": hit.get("eh_municipio", False),
                    "eh_intruso_geografico": False,
                    "capital_nome": hit["capital_nome"],
                    "lat": hit["lat"],
                    "lng": hit["lng"],
                    "fonte": hit.get("fonte", "wikidata_pais"),
                }

    chave = f"{'P' if eh_pais else 'S'}|{normalizar(reg['nome'])}|{normalizar(nome_pais_pt or nome_pais_en)}"
    if chave in cache_wd and cache_wd[chave].get("tem_capital"):
        return cache_wd[chave]

    res_v4 = buscar_capital_no_maptiler_v4(reg, capitais_nativas_v4, eh_pais)
    if res_v4 and res_v4.get("tem_capital"):
        cache_wd[chave] = res_v4
        return res_v4

    res_web = pesquisar_capital_na_web(reg, nome_pais_pt, nome_pais_en, eh_pais)
    if res_web and res_web.get("tem_capital"):
        cache_wd[chave] = res_web
        return res_web

    res_vazio = {"tem_capital": False, "eh_municipio": False, "eh_intruso_geografico": False}
    cache_wd[chave] = res_vazio
    return res_vazio


def gerar_capitais_em_cascata_dinamica():
    poligonos_paises = carregar_poligonos_paises()
    paises_n0, subdivisoes_brutas, capitais_nativas_v4, poligonos_v4_por_level = extrair_dados_planet_v4(MAPTILER_STYLE_URL)
    fronteiras_por_level = preparar_fronteiras_por_level(poligonos_v4_por_level)

    cache_wd = {}
    if os.path.exists(ARQUIVO_CACHE_WIKIDATA):
        try:
            with open(ARQUIVO_CACHE_WIKIDATA, "r", encoding="utf-8") as f:
                cache_wd = json.load(f)
        except Exception:
            cache_wd = {}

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

    def associar_pais_topologico(sub):
        pt = Point(sub["lng"], sub["lat"])
        for poly in poligonos_paises:
            if poly["prep"].contains(pt):
                if not sub["iso_pais"] and poly["iso"]:
                    sub["iso_pais"] = poly["iso"]
                return poly["nome_pt"], poly["nome_en"], poly["iso"]

        if sub["iso_pais"] and sub["iso_pais"] in pais_v4_por_iso:
            p = pais_v4_por_iso[sub["iso_pais"]]
            return p["nome"], p.get("nome_orig", p["nome"]), sub["iso_pais"]

        return "", "", ""

    arvore_pais = defaultdict(lambda: {"nome_en": "", "iso": "", "niveis": defaultdict(list)})
    for sub in subdivisoes_brutas:
        nome_pt, nome_en, iso_p = associar_pais_topologico(sub)
        if nome_pt:
            arvore_pais[nome_pt]["nome_en"] = nome_en or nome_pt
            if iso_p:
                arvore_pais[nome_pt]["iso"] = iso_p
            arvore_pais[nome_pt]["niveis"][sub["adm_level"]].append(sub)

    capitais_features = []
    vistos_cap = set()
    intrusos_por_level = defaultdict(set)

    # 1. Nível 0: Países (admin_level 20)
    for p in paises_n0:
        info = resolver_capital_completa(p, "", "", {}, eh_pais=True, capitais_nativas_v4=capitais_nativas_v4, cache_wd=cache_wd)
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
        iso_pais = dados_pais["iso"]
        niveis_dict = dados_pais["niveis"]
        proximo_nivel_logico = 1

        tabela_wd_pais = baixar_tabela_wikidata_pais(iso_pais, cache_wd)

        for adm_lvl in ESCADA_ADMIN_V4:
            if proximo_nivel_logico > 3:
                break

            candidatos = niveis_dict.get(adm_lvl, [])
            if not candidatos:
                continue

            if proximo_nivel_logico == 3 and len(candidatos) > 150:
                print(f"[{nome_pais_pt}] admin_level {adm_lvl} ignorado no Nível 3 (malha municipal: {len(candidatos)} itens).", flush=True)
                continue

            capitais_encontradas_nivel = 0
            municipios_nivel = 0
            amostra_teste = candidatos[:20]

            for reg in amostra_teste:
                info = resolver_capital_completa(
                    reg, nome_pais_pt, nome_pais_en, tabela_wd_pais, eh_pais=False,
                    capitais_nativas_v4=capitais_nativas_v4, cache_wd=cache_wd
                )
                if info.get("eh_municipio"):
                    municipios_nivel += 1
                if info.get("tem_capital"):
                    capitais_encontradas_nivel += 1

            if capitais_encontradas_nivel == 0:
                print(
                    f"[{nome_pais_pt}] admin_level {adm_lvl} sem capitais (apenas região) -> avançando para o próximo sem alterar Nível {proximo_nivel_logico}.",
                    flush=True,
                )
                continue

            if proximo_nivel_logico == 3 and municipios_nivel >= max(1, len(amostra_teste) // 2):
                print(f"[{nome_pais_pt}] admin_level {adm_lvl} coincide com municípios -> Nível 3 bloqueado.", flush=True)
                break

            nivel_atribuido = proximo_nivel_logico
            print(
                f"[{nome_pais_pt}] admin_level {adm_lvl} legitimado como REAL NÍVEL {nivel_atribuido} ({len(candidatos)} regiões).",
                flush=True,
            )

            # Agrupa por fronteira do mesmo admin_level; se não houver polígono para o ponto, trata como fronteira individual
            polys_lvl = fronteiras_por_level.get(adm_lvl, [])
            por_fronteira = defaultdict(list)
            sem_fronteira_idx = 0

            for reg in candidatos:
                info = resolver_capital_completa(
                    reg, nome_pais_pt, nome_pais_en, tabela_wd_pais, eh_pais=False,
                    capitais_nativas_v4=capitais_nativas_v4, cache_wd=cache_wd
                )
                if nivel_atribuido == 3 and info.get("eh_municipio"):
                    continue

                pt = Point(reg["lng"], reg["lat"])
                fronteira_id = None
                for f_idx, f_info in enumerate(polys_lvl):
                    if f_info["prep"].contains(pt):
                        fronteira_id = ("poly", f_idx, f_info["nome_norm"])
                        break
                if fronteira_id is None:
                    fronteira_id = ("solo", sem_fronteira_idx, normalizar(reg["nome"]))
                    sem_fronteira_idx += 1

                por_fronteira[fronteira_id].append((reg, info))

            # Dentro de cada fronteira, prevalece apenas 1 rótulo e 1 capital
            titulares_nivel = []
            for fronteira_id, pares in por_fronteira.items():
                nome_front_norm = fronteira_id[2]
                titular, excedentes = selecionar_titular_da_fronteira(pares, nome_front_norm)

                for reg_exc, _ in excedentes:
                    intrusos_por_level[str(adm_lvl)].add(reg_exc["nome"])
                    if reg_exc.get("nome_orig"):
                        intrusos_por_level[str(adm_lvl)].add(reg_exc["nome_orig"])

                reg_tit, info_tit = titular
                if not info_tit.get("tem_capital"):
                    if capitais_encontradas_nivel >= 3:
                        intrusos_por_level[str(adm_lvl)].add(reg_tit["nome"])
                        if reg_tit.get("nome_orig"):
                            intrusos_por_level[str(adm_lvl)].add(reg_tit["nome_orig"])
                    continue

                titulares_nivel.append((reg_tit, info_tit))

            # Garante também que a mesma capital oficial não apareça repetida por dois rótulos no mesmo nível/país
            por_capital_oficial = defaultdict(list)
            for reg_tit, info_tit in titulares_nivel:
                chave_cap_unica = (normalizar(nome_pais_pt), normalizar(info_tit["capital_nome"]))
                por_capital_oficial[chave_cap_unica].append((reg_tit, info_tit))

            for chave_cap_unica, pares in por_capital_oficial.items():
                titular_cap, excedentes_cap = selecionar_titular_da_fronteira(pares, "")
                for reg_exc, _ in excedentes_cap:
                    intrusos_por_level[str(adm_lvl)].add(reg_exc["nome"])
                    if reg_exc.get("nome_orig"):
                        intrusos_por_level[str(adm_lvl)].add(reg_exc["nome_orig"])

                reg_final, info_final = titular_cap
                cap_nome = info_final["capital_nome"]
                chave = (nivel_atribuido, normalizar(nome_pais_pt), normalizar(reg_final["nome"]), normalizar(cap_nome))
                if chave in vistos_cap:
                    continue
                vistos_cap.add(chave)

                capitais_features.append({
                    "type": "Feature",
                    "properties": {
                        "id": f"cap_n{nivel_atribuido}_{len(capitais_features)}",
                        "nome": cap_nome,
                        "regiao": reg_final["nome"],
                        "pais": nome_pais_pt,
                        "admin_level_origem": adm_lvl,
                        "nivel": nivel_atribuido,
                        "capital": nivel_atribuido + 1,
                        "fonte": info_final.get("fonte", ""),
                    },
                    "geometry": {"type": "Point", "coordinates": [info_final["lng"], info_final["lat"]]},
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