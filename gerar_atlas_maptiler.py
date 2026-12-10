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

import mapbox_vector_tile
from shapely.geometry import Point, shape
from shapely.ops import unary_union
from shapely.prepared import prep

MAPTILER_STYLE_URL = "https://api.maptiler.com/maps/01a236a5-c330-7750-ac7a-b7880efc4bfc/style.json?key=ioli7P5LedAxlBu2ayny"

ARQUIVO_CAPITAIS_SAIDA = "capitais.geojson"
ARQUIVO_INTRUSOS_SAIDA = "rotulos_intrusos.json"
ARQUIVO_CACHE_WIKIDATA = "_cache_wikidata_capitais.json"
WIKIDATA_SPARQL_URL = "https://query.wikidata.org/sparql"

ESCADA_ADMIN_V4 = [30, 40, 50, 60, 61, 70]

QIDS_MUNICIPIO = {
    "Q3184121", "Q484170", "Q2074737", "Q747074", "Q262166",
    "Q15284", "Q515", "Q3957", "Q13217644", "Q2555896", "Q3032114",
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


def baixar_bytes(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "AtlasMundialSeculoXXI/31.0 (https://minjoaoperes.github.io)"})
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


def converter_poligono_mvt(geom_dict, z, x, y, extent=4096.0):
    gtype = geom_dict.get("type")
    coords = geom_dict.get("coordinates", [])
    if gtype == "Polygon":
        aneis = [
            [list(tile_para_lnglat(x, y, z, pt[0], pt[1], extent)) for pt in anel]
            for anel in coords
        ]
        return {"type": "Polygon", "coordinates": aneis}
    if gtype == "MultiPolygon":
        polys = [
            [
                [list(tile_para_lnglat(x, y, z, pt[0], pt[1], extent)) for pt in anel]
                for anel in poly
            ]
            for poly in coords
        ]
        return {"type": "MultiPolygon", "coordinates": polys}
    return None


def extrair_admin_levels_do_filtro(filtro):
    if not filtro or not isinstance(filtro, list):
        return []
    texto = json.dumps(filtro)
    if "admin_level" not in texto:
        return []
    return sorted({int(m) for m in re.findall(r"\b(20|30|40|50|60|61|70|80)\b", texto)})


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

    source_layers_pontos = {"country_label", "state_label", "place", "place_label"}
    source_layers_polys = {"administrative", "boundary", "admin", "country", "state"}

    for layer in estilo.get("layers", []):
        if layer.get("source") != source_alvo:
            continue
        if (layer.get("layout") or {}).get("visibility", "visible") == "none":
            continue
        sl = layer.get("source-layer", "")
        if not sl:
            continue
        if layer.get("type") == "symbol":
            source_layers_pontos.add(sl)
        elif layer.get("type") in ("fill", "line"):
            source_layers_polys.add(sl)

    print(f"Fonte '{source_alvo}' selecionada | pontos={sorted(source_layers_pontos)} | polígonos={sorted(source_layers_polys)}", flush=True)

    template = templates_por_source[source_alvo]
    paises_n0 = []
    subdivisoes_brutas = []
    capitais_nativas_v4 = []
    poligonos_v4_por_level = defaultdict(lambda: defaultdict(list))
    vistos = set()
    vistos_cap_v4 = set()

    for z in (4, 6):
        total = 2 ** z
        print(f"Extraindo tiles (rótulos + polígonos de fronteira) no zoom {z}...", flush=True)
        for x in range(total):
            for y in range(total):
                url_t = template.replace("{z}", str(z)).replace("{x}", str(x)).replace("{y}", str(y))
                try:
                    raw = baixar_bytes(url_t, timeout=12)
                    if not raw:
                        continue
                    decoded = mapbox_vector_tile.decode(raw)
                except Exception:
                    continue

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

                        # Extração de polígonos de fronteira (para auditar rótulos intrusos no mesmo polígono + mesmo admin_level)
                        if gtype in ("Polygon", "MultiPolygon") and eh_layer_poly:
                            adm_p = normalizar_adm_level(props.get("admin_level"))
                            if adm_p in ([20] + ESCADA_ADMIN_V4):
                                if (z == 4 and adm_p <= 40) or (z == 6 and adm_p > 40):
                                    geom_geo = converter_poligono_mvt(geom, z, x, y, extent)
                                    if geom_geo:
                                        try:
                                            shp = shape(geom_geo)
                                            if not shp.is_empty:
                                                nome_p = str(
                                                    props.get("name:pt")
                                                    or props.get("name_pt")
                                                    or props.get("name")
                                                    or props.get("iso_a2")
                                                    or f"poly_{adm_p}_{x}_{y}"
                                                )
                                                chave_poly = normalizar(nome_p) or f"poly_{adm_p}_{x}_{y}"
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
                        iso_pais = str(
                            props.get("iso_a2")
                            or props.get("iso3166_1_alpha_2")
                            or props.get("country")
                            or ""
                        ).upper().strip()

                        # Coleta capitais/cidades nativas do MapTiler Planet v4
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

                        # Coleta rótulos administrativos (20, 30, 40, 50, 60, 61, 70)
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
                        if z == 6 and adm_level == 20:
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

    print(
        f"Extração v4 concluída: {len(paises_n0)} países (20) | {len(subdivisoes_brutas)} regiões (30..70) | "
        f"Polígonos extraídos por nível: { {k: len(v) for k, v in poligonos_v4_por_level.items()} }.",
        flush=True,
    )
    return paises_n0, subdivisoes_brutas, capitais_nativas_v4, poligonos_v4_por_level


def filtrar_intrusos_por_fronteira_v4(paises_n0, subdivisoes_brutas, poligonos_v4_por_level):
    """
    Cruza os rótulos (20..70) contra os polígonos administrativos do mesmo admin_level.
    Se houver >1 rótulo dentro da mesma fronteira e mesmo admin_level, mantém apenas o titular
    e grava os intrusos em rotulos_intrusos.json para ocultação no mapa.
    """
    todos_rotulos = paises_n0 + subdivisoes_brutas
    intrusos_por_level = defaultdict(set)
    indices_intrusos = set()

    polys_preparados = defaultdict(list)
    for adm_lvl, grupos in poligonos_v4_por_level.items():
        for chave_nome, lista_geoms in grupos.items():
            try:
                geom_unida = unary_union([g.buffer(0) for g in lista_geoms])
                if not geom_unida.is_empty:
                    polys_preparados[adm_lvl].append({
                        "nome_norm": chave_nome,
                        "prep": prep(geom_unida),
                        "centroide": geom_unida.representative_point(),
                    })
            except Exception:
                continue

    grupos_colisao = defaultdict(list)
    for idx, rot in enumerate(todos_rotulos):
        adm_lvl = rot["adm_level"]
        pt = Point(rot["lng"], rot["lat"])
        for p_idx, poly in enumerate(polys_preparados.get(adm_lvl, [])):
            if poly["prep"].contains(pt):
                grupos_colisao[(adm_lvl, p_idx)].append((idx, poly, pt))
                break

    for (adm_lvl, p_idx), candidatos in grupos_colisao.items():
        if len(candidatos) <= 1:
            continue
        poly_info = candidatos[0][1]
        melhor_idx = None
        melhor_score = None
        for idx, _, pt in candidatos:
            rot_norm = normalizar(todos_rotulos[idx]["nome"])
            rot_orig_norm = normalizar(todos_rotulos[idx].get("nome_orig", ""))
            match_nome = 0 if (poly_info["nome_norm"] and poly_info["nome_norm"] in (rot_norm, rot_orig_norm)) else 1
            score = (match_nome, pt.distance(poly_info["centroide"]))
            if melhor_score is None or score < melhor_score:
                melhor_score = score
                melhor_idx = idx

        for idx, _, _ in candidatos:
            if idx != melhor_idx:
                indices_intrusos.add(idx)
                intrusos_por_level[str(adm_lvl)].add(todos_rotulos[idx]["nome"])
                if todos_rotulos[idx].get("nome_orig"):
                    intrusos_por_level[str(adm_lvl)].add(todos_rotulos[idx]["nome_orig"])

    paises_limpos = [r for i, r in enumerate(paises_n0) if i not in indices_intrusos]
    offset = len(paises_n0)
    subs_limpas = [r for i, r in enumerate(subdivisoes_brutas) if (offset + i) not in indices_intrusos]

    saida_intrusos = {lvl: sorted(nomes) for lvl, nomes in intrusos_por_level.items()}
    with open(ARQUIVO_INTRUSOS_SAIDA, "w", encoding="utf-8") as f:
        json.dump(saida_intrusos, f, ensure_ascii=False, indent=2)

    print(
        f"Auditoria de fronteiras concluída: {len(indices_intrusos)} rótulos intrusos detectados e salvos em {ARQUIVO_INTRUSOS_SAIDA}.",
        flush=True,
    )
    return paises_limpos, subs_limpas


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
            if d > 220.0:
                continue
            prio = 0 if (eh_sub_tag and eh_homonima) else (1 if eh_sub_tag else 2)
            score = (prio, d)

        if melhor_score is None or score < melhor_score:
            melhor_score = score
            melhor = {
                "tem_capital": True,
                "eh_municipio": False,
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
            "User-Agent": "AtlasMundialSeculoXXI/31.0 (https://minjoaoperes.github.io)",
            "Accept": "application/sparql-results+json",
        },
    )
    for tentativa in range(3):
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            time.sleep(1.5 * (tentativa + 1))
    return None


def consultar_wikidata_bilingue(reg, nome_pais, eh_pais):
    termos = []
    if eh_pais:
        termos.append(("pt", reg["nome"]))
        if reg.get("nome_orig") and reg["nome_orig"] != reg["nome"]:
            termos.append(("en", reg["nome_orig"]))
    else:
        termos.append(("pt", f"{reg['nome']} {nome_pais}".strip()))
        if reg.get("nome_orig") and reg["nome_orig"] != reg["nome"]:
            termos.append(("en", f"{reg['nome_orig']} {nome_pais}".strip()))
        termos.append(("en", f"{reg['nome']} {nome_pais}".strip()))

    qids = []
    vistos_q = set()
    for lang, termo in termos:
        url_api = (
            f"https://www.wikidata.org/w/api.php?action=wbsearchentities&format=json&language={lang}&uselang=pt"
            f"&limit=3&search={urllib.parse.quote(termo)}"
        )
        try:
            req = urllib.request.Request(url_api, headers={"User-Agent": "AtlasMundialSeculoXXI/31.0"})
            with urllib.request.urlopen(req, timeout=12) as resp:
                data_s = json.loads(resp.read().decode("utf-8"))
            for item in data_s.get("search", []):
                qid = item.get("id")
                if qid and qid not in vistos_q:
                    vistos_q.add(qid)
                    qids.append(qid)
        except Exception:
            pass
        if len(qids) >= 4:
            break

    if not qids:
        return {"tem_capital": False, "eh_municipio": False}

    valores_qid = " ".join(f"wd:{q}" for q in qids[:5])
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
    resultado = {"tem_capital": False, "eh_municipio": False}

    if dados_sparql:
        bindings = dados_sparql.get("results", {}).get("bindings", [])
        instancias = {
            b["instancia"]["value"].rsplit("/", 1)[-1]
            for b in bindings
            if "instancia" in b
        }
        if instancias & QIDS_MUNICIPIO:
            resultado["eh_municipio"] = True

        for b in bindings:
            if "capitalLabel" in b and "coord" in b:
                cap_nome = b["capitalLabel"]["value"]
                m = re.search(r"Point\(([-\d\.]+)\s+([-\d\.]+)\)", b["coord"]["value"])
                if m and not re.match(r"^Q\d+$", cap_nome):
                    lat_c = round(float(m.group(2)), 5)
                    lng_c = round(float(m.group(1)), 5)
                    max_dist = 2500.0 if eh_pais else 900.0
                    if distancia_km(reg["lat"], reg["lng"], lat_c, lng_c) <= max_dist:
                        resultado["tem_capital"] = True
                        resultado["capital_nome"] = cap_nome
                        resultado["lng"] = lng_c
                        resultado["lat"] = lat_c
                        resultado["fonte"] = "wikidata"
                        break
    time.sleep(0.08)
    return resultado


def geocodificar_cidade_web(nome_cidade, nome_pais, lat_ref, lng_ref, eh_pais=False):
    q = f"{nome_cidade}, {nome_pais}".strip(", ") if not eh_pais else nome_cidade
    url = (
        "https://nominatim.openstreetmap.org/search?format=json&limit=3&accept-language=pt"
        f"&q={urllib.parse.quote(q)}"
    )
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "AtlasMundialSeculoXXI/31.0 (https://minjoaoperes.github.io)"})
        with urllib.request.urlopen(req, timeout=12) as resp:
            itens = json.loads(resp.read().decode("utf-8"))
        melhor_coord = None
        menor_d = 999999.0
        limite_km = 2500.0 if eh_pais else 750.0
        for it in itens:
            lat_c = round(float(it["lat"]), 5)
            lng_c = round(float(it["lon"]), 5)
            d = distancia_km(lat_ref, lng_ref, lat_c, lng_c)
            if d < menor_d and d <= limite_km:
                menor_d = d
                melhor_coord = (lat_c, lng_c)
        time.sleep(0.3)
        return melhor_coord
    except Exception:
        return None


def pesquisar_capital_na_web(reg, nome_pais, eh_pais):
    consultas = [("pt", reg["nome"] if eh_pais else f"{reg['nome']} {nome_pais}".strip())]
    if reg.get("nome_orig") and reg["nome_orig"] != reg["nome"]:
        consultas.append(("en", reg["nome_orig"] if eh_pais else f"{reg['nome_orig']} {nome_pais}".strip()))
    consultas.append(("en", reg["nome"] if eh_pais else f"{reg['nome']} {nome_pais}".strip()))

    for lang, termo in consultas:
        url_search = (
            f"https://{lang}.wikipedia.org/w/api.php?action=query&list=search&srlimit=1&format=json"
            f"&srsearch={urllib.parse.quote(termo)}"
        )
        try:
            req = urllib.request.Request(url_search, headers={"User-Agent": "AtlasMundialSeculoXXI/31.0"})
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
            req_w = urllib.request.Request(url_wiki, headers={"User-Agent": "AtlasMundialSeculoXXI/31.0"})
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
                req_s = urllib.request.Request(url_sum, headers={"User-Agent": "AtlasMundialSeculoXXI/31.0"})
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
                coords = geocodificar_cidade_web(candidato, nome_pais, reg["lat"], reg["lng"], eh_pais=eh_pais)
                if coords:
                    return {
                        "tem_capital": True,
                        "eh_municipio": False,
                        "capital_nome": candidato,
                        "lat": coords[0],
                        "lng": coords[1],
                        "fonte": f"web_{lang}",
                    }
        except Exception:
            continue
    return None


def resolver_capital_completa(reg, nome_pais, eh_pais, capitais_nativas_v4, cache_wd):
    chave = f"{'P' if eh_pais else 'S'}|{normalizar(reg['nome'])}|{normalizar(nome_pais)}"
    if chave in cache_wd and cache_wd[chave].get("tem_capital"):
        return cache_wd[chave]

    res_v4 = buscar_capital_no_maptiler_v4(reg, capitais_nativas_v4, eh_pais)
    if res_v4 and res_v4.get("tem_capital"):
        cache_wd[chave] = res_v4
        return res_v4

    resultado = consultar_wikidata_bilingue(reg, nome_pais, eh_pais)

    if not resultado["tem_capital"] and not resultado["eh_municipio"]:
        res_web = pesquisar_capital_na_web(reg, nome_pais, eh_pais)
        if res_web and res_web.get("tem_capital"):
            resultado = res_web

    cache_wd[chave] = resultado
    return resultado


def gerar_capitais_em_cascata_dinamica():
    paises_brutos, subdivisoes_brutas, capitais_nativas_v4, poligonos_v4_por_level = extrair_dados_planet_v4(MAPTILER_STYLE_URL)

    # Etapa obrigatória: detecta e elimina rótulos intrusos (mesma fronteira + mesmo admin_level)
    paises_n0, subdivisoes_limpas = filtrar_intrusos_por_fronteira_v4(
        paises_brutos, subdivisoes_brutas, poligonos_v4_por_level
    )

    cache_wd = {}
    if os.path.exists(ARQUIVO_CACHE_WIKIDATA):
        try:
            with open(ARQUIVO_CACHE_WIKIDATA, "r", encoding="utf-8") as f:
                cache_wd = json.load(f)
        except Exception:
            cache_wd = {}

    pais_por_iso = {p["iso_pais"]: p for p in paises_n0 if p["iso_pais"]}

    def associar_pais(sub):
        if sub["iso_pais"] and sub["iso_pais"] in pais_por_iso:
            return pais_por_iso[sub["iso_pais"]]["nome"]
        melhor_nome = ""
        menor_d = 999999.0
        for p in paises_n0:
            d = distancia_km(sub["lat"], sub["lng"], p["lat"], p["lng"])
            if d < menor_d:
                menor_d = d
                melhor_nome = p["nome"]
        return melhor_nome

    arvore_pais = defaultdict(lambda: defaultdict(list))
    for sub in subdivisoes_limpas:
        nome_pais = associar_pais(sub)
        if nome_pais:
            arvore_pais[nome_pais][sub["adm_level"]].append(sub)

    capitais_features = []
    vistos_cap = set()

    # 1. Nível 0: Países (admin_level 20)
    for p in paises_n0:
        info = resolver_capital_completa(p, "", eh_pais=True, capitais_nativas_v4=capitais_nativas_v4, cache_wd=cache_wd)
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
    for nome_pais, niveis_dict in sorted(arvore_pais.items()):
        proximo_nivel_logico = 1

        for adm_lvl in ESCADA_ADMIN_V4:
            if proximo_nivel_logico > 3:
                break

            candidatos = niveis_dict.get(adm_lvl, [])
            if not candidatos:
                continue

            if proximo_nivel_logico == 3 and len(candidatos) > 150:
                print(f"[{nome_pais}] admin_level {adm_lvl} ignorado no Nível 3 (malha municipal: {len(candidatos)} itens).", flush=True)
                continue

            amostra = candidatos[:8]
            capitais_encontradas_amostra = 0
            municipios_amostra = 0

            for reg in amostra:
                info = resolver_capital_completa(reg, nome_pais, eh_pais=False, capitais_nativas_v4=capitais_nativas_v4, cache_wd=cache_wd)
                if info.get("eh_municipio"):
                    municipios_amostra += 1
                if info.get("tem_capital"):
                    capitais_encontradas_amostra += 1

            if capitais_encontradas_amostra == 0:
                print(
                    f"[{nome_pais}] admin_level {adm_lvl} sem capitais (apenas região) -> avançando para o próximo sem alterar Nível {proximo_nivel_logico}.",
                    flush=True,
                )
                continue

            if proximo_nivel_logico == 3 and municipios_amostra >= max(1, len(amostra) // 2):
                print(f"[{nome_pais}] admin_level {adm_lvl} coincide com municípios -> Nível 3 bloqueado.", flush=True)
                break

            nivel_atribuido = proximo_nivel_logico
            print(
                f"[{nome_pais}] admin_level {adm_lvl} legitimado como REAL NÍVEL {nivel_atribuido} ({len(candidatos)} regiões).",
                flush=True,
            )

            for reg in candidatos:
                info = resolver_capital_completa(reg, nome_pais, eh_pais=False, capitais_nativas_v4=capitais_nativas_v4, cache_wd=cache_wd)
                if nivel_atribuido == 3 and info.get("eh_municipio"):
                    continue
                if not info.get("tem_capital"):
                    continue

                cap_nome = info["capital_nome"]
                chave = (nivel_atribuido, normalizar(nome_pais), normalizar(reg["nome"]), normalizar(cap_nome))
                if chave in vistos_cap:
                    continue
                vistos_cap.add(chave)

                capitais_features.append({
                    "type": "Feature",
                    "properties": {
                        "id": f"cap_n{nivel_atribuido}_{len(capitais_features)}",
                        "nome": cap_nome,
                        "regiao": reg["nome"],
                        "pais": nome_pais,
                        "admin_level_origem": adm_lvl,
                        "nivel": nivel_atribuido,
                        "capital": nivel_atribuido + 1,
                        "fonte": info.get("fonte", ""),
                    },
                    "geometry": {"type": "Point", "coordinates": [info["lng"], info["lat"]]},
                })

            proximo_nivel_logico += 1

    with open(ARQUIVO_CACHE_WIKIDATA, "w", encoding="utf-8") as f_wd:
        json.dump(cache_wd, f_wd, ensure_ascii=False)

    with open(ARQUIVO_CAPITAIS_SAIDA, "w", encoding="utf-8") as f_cap:
        json.dump({"type": "FeatureCollection", "features": capitais_features}, f_cap, ensure_ascii=False, separators=(",", ":"))

    resumo = {n: sum(1 for f in capitais_features if f["properties"]["nivel"] == n) for n in (0, 1, 2, 3)}
    print(f"Concluído: {len(capitais_features)} capitais salvas em {ARQUIVO_CAPITAIS_SAIDA} {resumo}.", flush=True)


if __name__ == "__main__":
    gerar_capitais_em_cascata_dinamica()
