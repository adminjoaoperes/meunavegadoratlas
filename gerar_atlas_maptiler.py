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
WIKIDATA_SPARQL_URL = "https://query.wikidata.org/sparql"

MAX_WORKERS_TILES = 48

MAPA_NIVEL_LOGICO = {
    20: 0,
    30: 1,
    40: 1,
    50: 2,
    60: 3,
    61: 3,
    70: 3,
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


def baixar_bytes(url, timeout=10):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "AtlasMundialSeculoXXI/36.0 (https://minjoaoperes.github.io)"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        return gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw


def baixar_json(url, timeout=15):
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


def normalizar_adm_level(adm_raw):
    if adm_raw is None:
        return None
    try:
        val = int(adm_raw)
        return val * 10 if val < 10 else val
    except Exception:
        return None


def carregar_poligonos_paises():
    print("Carregando polígonos de países (Admin 0)...", flush=True)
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
            })
    print(f"Países carregados: {len(lista)}.", flush=True)
    return lista


def extrair_maptiler_v4(style_url):
    print("Lendo style.json da fonte 'v4'...", flush=True)
    estilo = baixar_json(style_url)
    parsed = urllib.parse.urlparse(style_url)
    api_key = urllib.parse.parse_qs(parsed.query).get("key", [""])[0]

    templates = {}
    for src_nome, src_def in estilo.get("sources", {}).items():
        if src_def.get("type") != "vector":
            continue
        if "tiles" in src_def:
            templates[src_nome] = src_def["tiles"][0]
        elif "url" in src_def:
            tj_url = src_def["url"]
            if api_key and "key=" not in tj_url:
                tj_url += ("&" if "?" in tj_url else "?") + f"key={api_key}"
            try:
                tj = baixar_json(tj_url)
                if tj.get("tiles"):
                    templates[src_nome] = tj["tiles"][0]
            except Exception:
                pass

    source_alvo = "v4" if "v4" in templates else next(iter(templates.keys()), None)
    if not source_alvo:
        raise RuntimeError("Nenhuma fonte vetorial encontrada no style.json.")

    template = templates[source_alvo]
    layers_pontos = {"country_label", "state_label", "place_label", "place"}
    layers_polys = {"boundary", "administrative"}

    paises = []
    regioes = []
    capitais_nacionais_v4 = []
    poligonos_por_level = defaultdict(lambda: defaultdict(list))
    vistos = set()
    pontos_terra = []

    def baixar_tile(args):
        z, x, y = args
        url_t = template.replace("{z}", str(z)).replace("{x}", str(x)).replace("{y}", str(y))
        try:
            raw = baixar_bytes(url_t, timeout=6)
            return z, x, y, mapbox_vector_tile.decode(raw) if raw else None
        except Exception:
            return z, x, y, None

    def processar_tile(z, x, y, decoded):
        if not decoded:
            return
        for sl_nome, ldata in decoded.items():
            eh_ponto = sl_nome in layers_pontos
            eh_poly = sl_nome in layers_polys
            if not eh_ponto and not eh_poly:
                continue

            extent = float(ldata.get("extent", 4096))
            for feat in ldata.get("features", []):
                geom = feat.get("geometry", {})
                gtype = geom.get("type")
                props = feat.get("properties", {})

                if gtype in ("Polygon", "MultiPolygon") and eh_poly:
                    adm_p = normalizar_adm_level(props.get("admin_level"))
                    if adm_p in MAPA_NIVEL_LOGICO and adm_p > 20:
                        nome_p = str(props.get("name:pt") or props.get("name_pt") or props.get("name") or "").strip()
                        chave_p = normalizar(nome_p)
                        if chave_p:
                            coords = geom.get("coordinates", [])
                            if gtype == "Polygon":
                                gdict = {
                                    "type": "Polygon",
                                    "coordinates": [
                                        [list(tile_para_lnglat(x, y, z, pt[0], pt[1], extent)) for pt in anel]
                                        for anel in coords
                                    ],
                                }
                            else:
                                gdict = {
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
                                shp = shape(gdict)
                                if not shp.is_empty:
                                    poligonos_por_level[adm_p][chave_p].append(shp)
                            except Exception:
                                pass
                    continue

                if gtype != "Point" or not eh_ponto:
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
                pontos_terra.append((lng, lat))

                iso = str(
                    props.get("iso_a2")
                    or props.get("iso3166_1_alpha_2")
                    or props.get("country")
                    or ""
                ).upper().strip()

                cap_tag = str(props.get("capital") or "").strip().lower()
                if cap_tag in ("2", "country", "national", "capital", "true", "yes", "1"):
                    capitais_nacionais_v4.append({
                        "nome": nome_pt,
                        "iso": iso,
                        "lat": lat,
                        "lng": lng,
                    })

                adm_level = normalizar_adm_level(props.get("admin_level"))
                cls = str(props.get("class") or "").lower()
                if adm_level is None and (sl_nome == "country_label" or cls == "country"):
                    adm_level = 20

                if adm_level not in MAPA_NIVEL_LOGICO:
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
                    "iso": iso,
                    "adm_level": adm_level,
                    "lat": lat,
                    "lng": lng,
                }
                if adm_level == 20:
                    paises.append(item)
                else:
                    regioes.append(item)

    def rodar_lote(tiles, desc):
        print(f"{desc} ({len(tiles)} tiles)...", flush=True)
        with ThreadPoolExecutor(max_workers=MAX_WORKERS_TILES) as pool:
            for fut in as_completed([pool.submit(baixar_tile, t) for t in tiles]):
                z, x, y, dec = fut.result()
                processar_tile(z, x, y, dec)

    # Zooms 4, 6 e 8 (suficiente para todas as divisões administrativas sem estourar o runner)
    for z in (4, 6):
        n = 2 ** z
        rodar_lote([(z, x, y) for x in range(n) for y in range(n)], f"Extraindo zoom {z}")

    n8 = 255
    tiles_z8 = set()
    for lng, lat in pontos_terra:
        tx, ty = lnglat_para_tile(lng, lat, 8)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                tiles_z8.add((8, max(0, min(n8, tx + dx)), max(0, min(n8, ty + dy))))
    rodar_lote(sorted(tiles_z8), "Extraindo zoom 8 terrestre")

    print(f"Extração concluída: {len(paises)} países | {len(regioes)} regiões.", flush=True)
    return paises, regioes, capitais_nacionais_v4, poligonos_por_level


def consultar_wikidata_sparql(query):
    url = f"{WIKIDATA_SPARQL_URL}?format=json&query={urllib.parse.quote(query)}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "AtlasMundialSeculoXXI/36.0 (https://minjoaoperes.github.io)",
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


def baixar_wikidata_pais(iso):
    if not iso or len(iso) != 2:
        return None, {}

    sparql = f"""
    SELECT DISTINCT ?paisCapLabel ?paisCoord ?subLabel ?subAlt ?capLabel ?coord WHERE {{
      ?pais wdt:P297 "{iso}" .
      OPTIONAL {{
        ?pais wdt:P36 ?paisCap .
        ?paisCap wdt:P625 ?paisCoord .
      }}
      OPTIONAL {{
        ?sub wdt:P17 ?pais ;
             wdt:P36 ?cap .
        ?cap wdt:P625 ?coord .
        OPTIONAL {{ ?sub skos:altLabel ?subAlt . FILTER(LANG(?subAlt) IN ("pt", "en", "es", "fr")) }}
      }}
      SERVICE wikibase:label {{ bd:serviceParam wikibase:language "pt,pt-br,en,es,fr,de,it". }}
    }}
    LIMIT 800
    """
    dados = consultar_wikidata_sparql(sparql)
    cap_nacional = None
    mapa_subs = {}

    if not dados:
        return None, {}

    for b in dados.get("results", {}).get("bindings", []):
        if not cap_nacional and "paisCapLabel" in b and "paisCoord" in b:
            c_lbl = b["paisCapLabel"]["value"]
            m = re.search(r"Point\(([-\d\.]+)\s+([-\d\.]+)\)", b["paisCoord"]["value"])
            if m and not re.match(r"^Q\d+$", c_lbl):
                cap_nacional = {
                    "capital_nome": c_lbl,
                    "lng": round(float(m.group(1)), 5),
                    "lat": round(float(m.group(2)), 5),
                }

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

        reg_cap = {
            "capital_nome": cap_lbl,
            "lng": round(float(m.group(1)), 5),
            "lat": round(float(m.group(2)), 5),
        }
        norm_s = normalizar(sub_lbl)
        if norm_s and norm_s not in mapa_subs:
            mapa_subs[norm_s] = reg_cap

        alt_lbl = b.get("subAlt", {}).get("value", "")
        if alt_lbl:
            norm_a = normalizar(alt_lbl)
            if norm_a and norm_a not in mapa_subs:
                mapa_subs[norm_a] = reg_cap

    time.sleep(0.12)
    return cap_nacional, mapa_subs


def executar():
    poligonos_paises = carregar_poligonos_paises()
    paises_v4, regioes_v4, capitais_nacionais_v4, poligonos_por_level = extrair_maptiler_v4(MAPTILER_STYLE_URL)

    # Prepara polígonos das fronteiras administrativas do v4 para eliminar rótulos redundantes dentro da mesma fronteira
    fronteiras_prep = defaultdict(list)
    for adm_lvl, grupos in poligonos_por_level.items():
        for nome_norm, geoms in grupos.items():
            try:
                uniao = unary_union([g.buffer(0) for g in geoms if not g.is_empty])
                if not uniao.is_empty:
                    fronteiras_prep[adm_lvl].append((nome_norm, prep(uniao)))
            except Exception:
                continue

    # Associa países do v4 aos polígonos Admin 0
    pais_por_iso = {p["iso"]: p for p in paises_v4 if p["iso"]}
    for poly in poligonos_paises:
        iso = poly["iso"]
        if iso in pais_por_iso:
            poly["nome_pt"] = pais_por_iso[iso]["nome"]
        else:
            poly["nome_pt"] = poly["nome_en"]
            for p in paises_v4:
                if poly["prep"].contains(Point(p["lng"], p["lat"])):
                    poly["nome_pt"] = p["nome"]
                    if not p["iso"] and iso:
                        p["iso"] = iso
                    break

    def descobrir_pais(item):
        pt = Point(item["lng"], item["lat"])
        for poly in poligonos_paises:
            if poly["prep"].contains(pt):
                if not item["iso"] and poly["iso"]:
                    item["iso"] = poly["iso"]
                return poly["nome_pt"], poly["iso"]
        if item["iso"] and item["iso"] in pais_por_iso:
            return pais_por_iso[item["iso"]]["nome"], item["iso"]
        return "", ""

    # Baixa todas as capitais do Wikidata por país em bloco
    isos_ativos = sorted({p["iso"] for p in paises_v4 if p["iso"]} | {poly["iso"] for poly in poligonos_paises if poly["iso"]})
    print(f"Consultando capitais no Wikidata para {len(isos_ativos)} países...", flush=True)
    wd_nacional_por_iso = {}
    wd_subs_por_iso = {}
    for iso in isos_ativos:
        cap_nac, mapa_s = baixar_wikidata_pais(iso)
        if cap_nac:
            wd_nacional_por_iso[iso] = cap_nac
        wd_subs_por_iso[iso] = mapa_s

    capitais_features = []
    intrusos_por_level = defaultdict(set)
    vistos_cap = set()

    # 1) Nível 0: Países (admin_level 20) — deduplica rótulos redundantes por ISO
    paises_unicos = {}
    for p in paises_v4:
        _, iso = descobrir_pais(p)
        chave_p = iso or normalizar(p["nome"])
        if chave_p in paises_unicos:
            intrusos_por_level["20"].add(p["nome"])
            if p.get("nome_orig"):
                intrusos_por_level["20"].add(p["nome_orig"])
            continue
        paises_unicos[chave_p] = p

        cap = wd_nacional_por_iso.get(iso)
        fonte = "wikidata"
        if not cap:
            for cn in capitais_nacionais_v4:
                if cn["iso"] == iso and iso:
                    cap = {"capital_nome": cn["nome"], "lat": cn["lat"], "lng": cn["lng"]}
                    fonte = "maptiler_v4"
                    break
        if not cap:
            continue

        capitais_features.append({
            "type": "Feature",
            "properties": {
                "id": f"cap_n0_{len(capitais_features)}",
                "nome": cap["capital_nome"],
                "regiao": p["nome"],
                "pais": p["nome"],
                "admin_level_origem": 20,
                "nivel": 0,
                "capital": 1,
                "fonte": fonte,
            },
            "geometry": {"type": "Point", "coordinates": [cap["lng"], cap["lat"]]},
        })

    # 2) Níveis 1, 2 e 3: Regiões administrativas (30..70)
    # Agrupa por (pais, admin_level) e elimina redundâncias dentro da mesma fronteira ou mesma capital
    grupos_pais_level = defaultdict(list)
    for reg in regioes_v4:
        nome_pais, iso = descobrir_pais(reg)
        if nome_pais:
            reg["nome_pais"] = nome_pais
            reg["iso"] = iso
            grupos_pais_level[(nome_pais, iso, reg["adm_level"])].append(reg)

    for (nome_pais, iso, adm_lvl), lista_regs in sorted(grupos_pais_level.items()):
        nivel_logico = MAPA_NIVEL_LOGICO[adm_lvl]
        mapa_wd = wd_subs_por_iso.get(iso, {})
        polys_lvl = fronteiras_prep.get(adm_lvl, [])

        # Passo A: Dentro da mesma fronteira poligonal no mesmo admin_level, prevalece apenas 1 rótulo
        por_fronteira = defaultdict(list)
        solo_idx = 0
        for reg in lista_regs:
            pt = Point(reg["lng"], reg["lat"])
            fid = None
            for idx_f, (fnorm, fprep) in enumerate(polys_lvl):
                if fprep.contains(pt):
                    fid = ("poly", idx_f, fnorm)
                    break
            if fid is None:
                fid = ("solo", solo_idx, normalizar(reg["nome"]))
                solo_idx += 1
            por_fronteira[fid].append(reg)

        candidatos_filtrados = []
        for fid, regs_na_fronteira in por_fronteira.items():
            fnorm = fid[2]
            regs_na_fronteira.sort(
                key=lambda r: (
                    0 if fnorm and fnorm in (normalizar(r["nome"]), normalizar(r.get("nome_orig", ""))) else 1,
                    0 if (normalizar(r["nome"]) in mapa_wd or normalizar(r.get("nome_orig", "")) in mapa_wd) else 1,
                    len(r["nome"]),
                )
            )
            candidatos_filtrados.append(regs_na_fronteira[0])
            for redundante in regs_na_fronteira[1:]:
                intrusos_por_level[str(adm_lvl)].add(redundante["nome"])
                if redundante.get("nome_orig"):
                    intrusos_por_level[str(adm_lvl)].add(redundante["nome_orig"])

        # Passo B: Resolve cada região no Wikidata e elimina duplicatas que apontam para a mesma capital
        por_capital = defaultdict(list)
        for reg in candidatos_filtrados:
            cap = mapa_wd.get(normalizar(reg["nome"])) or mapa_wd.get(normalizar(reg.get("nome_orig", "")))
            if not cap:
                continue
            chave_cap = (normalizar(nome_pais), normalizar(cap["capital_nome"]))
            por_capital[chave_cap].append((reg, cap))

        for chave_cap, pares in por_capital.items():
            pares.sort(
                key=lambda par: (
                    0 if normalizar(par[0]["nome"]) in chave_cap else 1,
                    len(par[0]["nome"]),
                )
            )
            reg_titular, cap_titular = pares[0]
            for reg_dup, _ in pares[1:]:
                intrusos_por_level[str(adm_lvl)].add(reg_dup["nome"])
                if reg_dup.get("nome_orig"):
                    intrusos_por_level[str(adm_lvl)].add(reg_dup["nome_orig"])

            chave_unica = (nivel_logico, normalizar(nome_pais), normalizar(reg_titular["nome"]), normalizar(cap_titular["capital_nome"]))
            if chave_unica in vistos_cap:
                continue
            vistos_cap.add(chave_unica)

            capitais_features.append({
                "type": "Feature",
                "properties": {
                    "id": f"cap_n{nivel_logico}_{len(capitais_features)}",
                    "nome": cap_titular["capital_nome"],
                    "regiao": reg_titular["nome"],
                    "pais": nome_pais,
                    "admin_level_origem": adm_lvl,
                    "nivel": nivel_logico,
                    "capital": nivel_logico + 1,
                    "fonte": "wikidata",
                },
                "geometry": {"type": "Point", "coordinates": [cap_titular["lng"], cap_titular["lat"]]},
            })

    saida_intrusos = {lvl: sorted(nomes) for lvl, nomes in intrusos_por_level.items()}
    with open(ARQUIVO_INTRUSOS_SAIDA, "w", encoding="utf-8") as f_int:
        json.dump(saida_intrusos, f_int, ensure_ascii=False, indent=2)

    with open(ARQUIVO_CAPITAIS_SAIDA, "w", encoding="utf-8") as f_cap:
        json.dump({"type": "FeatureCollection", "features": capitais_features}, f_cap, ensure_ascii=False, separators=(",", ":"))

    total_intrusos = sum(len(v) for v in saida_intrusos.values())
    resumo = {n: sum(1 for f in capitais_features if f["properties"]["nivel"] == n) for n in (0, 1, 2, 3)}
    print(
        f"Concluído: {len(capitais_features)} capitais salvas em {ARQUIVO_CAPITAIS_SAIDA} {resumo} | "
        f"{total_intrusos} rótulos redundantes salvos em {ARQUIVO_INTRUSOS_SAIDA}.",
        flush=True,
    )


if __name__ == "__main__":
    executar()
