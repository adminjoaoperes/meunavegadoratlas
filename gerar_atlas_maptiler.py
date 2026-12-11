import gzip
import json
import math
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

ESCADA_ADMIN_V4 = [30, 40, 50, 60, 61, 70]
MAX_WORKERS_TILES = 48

QIDS_MUNICIPIO = {
    "Q3184121", "Q484170", "Q2074737", "Q747074", "Q262166",
    "Q15284", "Q515", "Q3957", "Q13217644", "Q2555896", "Q3032114",
}


def normalizar(texto):
    if not texto:
        return ""
    s = unicodedata.normalize("NFKD", str(texto)).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"\s*\([^)]*\)", "", s).strip()
    s = re.sub(
        r"^(?:Wilaya|Provincia|Província|Province|Estado|Região|Región|Region|Région|Prefecture|"
        r"Oblast|Distrito|Département|Departamento|Department|Governorate|County|Condado|"
        r"Arrondissement|Município|Municipio|Voivodeship|Krai|Okrug|Canton|Cantão|"
        r"Comunidade|Comunidad|Regierungsbezirk|Land|Bundesland)\s+"
        r"(?:de\s+la|de\s+las|de\s+los|de|del|do|da|dos|das|des|du|of|d')?\s*",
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


def baixar_bytes(url, timeout=10):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "AtlasMundialSeculoXXI/41.0 (https://minjoaoperes.github.io)"},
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
        nome_long = str(props.get("NAME_LONG") or props.get("FORMAL_EN") or nome_en).strip()
        shp = shape(feat["geometry"]).buffer(0)
        if not shp.is_empty:
            lista.append({
                "iso": iso,
                "nome_en": nome_en,
                "nome_long": nome_long,
                "prep": prep(shp.buffer(0.35)),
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
    cidades_v4 = []
    poligonos_por_level = defaultdict(lambda: defaultdict(list))
    vistos_pais = set()
    vistos_reg = set()
    vistos_cid = set()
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
                    if adm_p in ESCADA_ADMIN_V4:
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
                nome_orig = str(props.get("name") or "").strip()
                nome_en = str(props.get("name:en") or "").strip()
                if not nome_pt:
                    continue

                variantes_nome = {n for n in (nome_pt, nome_orig, nome_en) if n}
                lng, lat = tile_para_lnglat(x, y, z, geom["coordinates"][0], geom["coordinates"][1], extent)
                pontos_terra.append((lng, lat))

                iso = str(
                    props.get("iso_a2")
                    or props.get("iso3166_1_alpha_2")
                    or props.get("country")
                    or ""
                ).upper().strip()

                cls = str(props.get("class") or "").lower()
                cap_tag = str(props.get("capital") or "").strip().lower()
                if cls in ("city", "town", "village") or cap_tag:
                    chave_c = (normalizar_estrito(nome_pt), round(lat, 1), round(lng, 1))
                    if chave_c not in vistos_cid:
                        vistos_cid.add(chave_c)
                        cidades_v4.append({
                            "nome": nome_pt,
                            "variantes": variantes_nome,
                            "iso": iso,
                            "cap_tag": cap_tag,
                            "lat": lat,
                            "lng": lng,
                        })

                adm_level = normalizar_adm_level(props.get("admin_level"))
                if adm_level is None and (sl_nome == "country_label" or cls == "country"):
                    adm_level = 20

                if adm_level != 20 and adm_level not in ESCADA_ADMIN_V4:
                    continue
                if z == 4 and adm_level > 40:
                    continue
                if z > 4 and adm_level == 20:
                    continue

                if adm_level == 20:
                    chave_p = (iso, normalizar_estrito(nome_pt), round(lat, 0), round(lng, 0))
                    if chave_p in vistos_pais:
                        continue
                    vistos_pais.add(chave_p)
                    paises.append({
                        "nome": nome_pt,
                        "variantes": variantes_nome,
                        "iso": iso,
                        "adm_level": 20,
                        "lat": lat,
                        "lng": lng,
                    })
                else:
                    chave_r = (adm_level, normalizar_estrito(nome_pt), round(lat, 1), round(lng, 1))
                    if chave_r in vistos_reg:
                        continue
                    vistos_reg.add(chave_r)
                    regioes.append({
                        "nome": nome_pt,
                        "variantes": variantes_nome,
                        "iso": iso,
                        "adm_level": adm_level,
                        "lat": lat,
                        "lng": lng,
                    })

    def rodar_lote(tiles, desc):
        print(f"{desc} ({len(tiles)} tiles)...", flush=True)
        with ThreadPoolExecutor(max_workers=MAX_WORKERS_TILES) as pool:
            for fut in as_completed([pool.submit(baixar_tile, t) for t in tiles]):
                z, x, y, dec = fut.result()
                processar_tile(z, x, y, dec)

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

    print(f"Extração concluída: {len(paises)} países | {len(regioes)} regiões | {len(cidades_v4)} cidades.", flush=True)
    return paises, regioes, cidades_v4, poligonos_por_level


def consultar_wikidata_sparql(query):
    url = f"{WIKIDATA_SPARQL_URL}?format=json&query={urllib.parse.quote(query)}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "AtlasMundialSeculoXXI/41.0 (https://minjoaoperes.github.io)",
            "Accept": "application/sparql-results+json",
        },
    )
    for tentativa in range(3):
        try:
            with urllib.request.urlopen(req, timeout=35) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            time.sleep(1.5 * (tentativa + 1))
    return None


def baixar_wikidata_pais(iso):
    """
    Busca em bloco:
    1) Capital nacional do país;
    2) Todas as divisões administrativas reais ligadas ao país (wdt:P150 / wdt:P131),
       classificadas por tipo de instância (wdt:P31) e com suas capitais (wdt:P36),
       permitindo saber exatamente quais entidades pertencem àquele nível no país
       (incluindo ilhas-província legítimas da América Central/Caribe como Islas de la Bahía).
    """
    if not iso or len(iso) != 2:
        return None, {}, defaultdict(set)

    sparql = f"""
    SELECT DISTINCT ?paisCapLabel ?paisCoord ?sub ?subLabelPt ?subLabelEn ?subLabelFr ?subLabelEs ?subAlt ?capLabel ?coord ?instancia WHERE {{
      ?pais wdt:P297 "{iso}" .
      OPTIONAL {{
        ?pais wdt:P36 ?paisCap .
        ?paisCap wdt:P625 ?paisCoord .
      }}
      OPTIONAL {{
        ?pais wdt:P150+ ?sub .
        OPTIONAL {{ ?sub wdt:P31 ?instancia . }}
        OPTIONAL {{
          ?sub wdt:P36 ?cap .
          ?cap wdt:P625 ?coord .
        }}
        OPTIONAL {{ ?sub rdfs:label ?subLabelPt . FILTER(LANG(?subLabelPt) IN ("pt", "pt-br")) }}
        OPTIONAL {{ ?sub rdfs:label ?subLabelEn . FILTER(LANG(?subLabelEn) = "en") }}
        OPTIONAL {{ ?sub rdfs:label ?subLabelFr . FILTER(LANG(?subLabelFr) = "fr") }}
        OPTIONAL {{ ?sub rdfs:label ?subLabelEs . FILTER(LANG(?subLabelEs) = "es") }}
        OPTIONAL {{ ?sub skos:altLabel ?subAlt . FILTER(LANG(?subAlt) IN ("pt", "en", "fr", "es")) }}
      }}
      SERVICE wikibase:label {{ bd:serviceParam wikibase:language "pt,pt-br,en,fr,es,de,it". }}
    }}
    LIMIT 3500
    """
    dados = consultar_wikidata_sparql(sparql)
    cap_nacional = None
    mapa_subs = {}
    nomes_por_instancia = defaultdict(set)

    if not dados:
        return None, {}, nomes_por_instancia

    instancias_por_sub = defaultdict(set)
    for b in dados.get("results", {}).get("bindings", []):
        sub_uri = b.get("sub", {}).get("value", "")
        if sub_uri and "instancia" in b:
            instancias_por_sub[sub_uri].add(b["instancia"]["value"].rsplit("/", 1)[-1])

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

        sub_uri = b.get("sub", {}).get("value", "")
        if not sub_uri:
            continue

        qids_sub = instancias_por_sub.get(sub_uri, set())
        eh_mun = bool(qids_sub & QIDS_MUNICIPIO)

        nomes_sub = set()
        for campo in ("subLabelPt", "subLabelEn", "subLabelFr", "subLabelEs", "subAlt"):
            val = b.get(campo, {}).get("value", "")
            if val and not re.match(r"^Q\d+$", val):
                nomes_sub.add(val)

        for val in nomes_sub:
            for qid in qids_sub:
                nomes_por_instancia[qid].add(normalizar(val))
                nomes_por_instancia[qid].add(normalizar_estrito(val))
            nomes_por_instancia["__TODAS_SUBS__"].add(normalizar(val))
            nomes_por_instancia["__TODAS_SUBS__"].add(normalizar_estrito(val))

        cap_lbl = b.get("capLabel", {}).get("value", "")
        coord_str = b.get("coord", {}).get("value", "")
        if cap_lbl and coord_str and not re.match(r"^Q\d+$", cap_lbl):
            m = re.search(r"Point\(([-\d\.]+)\s+([-\d\.]+)\)", coord_str)
            if m:
                reg_cap = {
                    "capital_nome": cap_lbl,
                    "lng": round(float(m.group(1)), 5),
                    "lat": round(float(m.group(2)), 5),
                    "eh_municipio": eh_mun,
                    "qids": qids_sub,
                }
                for val in nomes_sub:
                    for chave_n in (normalizar(val), normalizar_estrito(val)):
                        if chave_n and chave_n not in mapa_subs:
                            mapa_subs[chave_n] = reg_cap

    time.sleep(0.12)
    return cap_nacional, mapa_subs, nomes_por_instancia


def encontrar_capital_regiao(reg, mapa_wd, cidades_v4, iso):
    for nome_cand in reg["variantes"]:
        for chave_n in (normalizar_estrito(nome_cand), normalizar(nome_cand)):
            if chave_n and chave_n in mapa_wd:
                return mapa_wd[chave_n]

    norms_reg = {normalizar(n) for n in reg["variantes"] if normalizar(n)}
    for cid in cidades_v4:
        if iso and cid["iso"] and cid["iso"] != iso:
            continue
        if cid["cap_tag"] in ("2", "country", "national", "capital", "true", "yes", "1"):
            continue
        norms_cid = {normalizar(n) for n in cid["variantes"] if normalizar(n)}
        if norms_reg & norms_cid:
            return {
                "capital_nome": cid["nome"],
                "lat": cid["lat"],
                "lng": cid["lng"],
                "eh_municipio": False,
                "qids": set(),
            }
    return None


def executar():
    poligonos_paises = carregar_poligonos_paises()
    paises_v4, regioes_v4, cidades_v4, poligonos_por_level = extrair_maptiler_v4(MAPTILER_STYLE_URL)

    fronteiras_prep = defaultdict(list)
    for adm_lvl, grupos in poligonos_por_level.items():
        for nome_norm, geoms in grupos.items():
            try:
                uniao = unary_union([g.buffer(0) for g in geoms if not g.is_empty])
                if not uniao.is_empty:
                    fronteiras_prep[adm_lvl].append((nome_norm, prep(uniao)))
            except Exception:
                continue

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

    isos_ativos = sorted({p["iso"] for p in paises_v4 if p["iso"]} | {poly["iso"] for poly in poligonos_paises if poly["iso"]})
    print(f"Consultando estrutura administrativa no Wikidata para {len(isos_ativos)} países...", flush=True)
    wd_nacional_por_iso = {}
    wd_subs_por_iso = {}
    wd_instancias_por_iso = {}
    for iso in isos_ativos:
        cap_nac, mapa_s, mapa_inst = baixar_wikidata_pais(iso)
        if cap_nac:
            wd_nacional_por_iso[iso] = cap_nac
        wd_subs_por_iso[iso] = mapa_s
        wd_instancias_por_iso[iso] = mapa_inst

    capitais_features = []
    intrusos_por_level = defaultdict(set)
    vistos_cap = set()

    # =========================================================================
    # 1) ADMIN_LEVEL 20: Países e Territórios (deduplica e exclui excedentes)
    # =========================================================================
    paises_por_iso_agrupado = defaultdict(list)
    paises_sem_iso = []
    for p in paises_v4:
        nome_p_oficial, iso = descobrir_pais(p)
        if iso:
            p["nome_oficial_poligono"] = nome_p_oficial
            paises_por_iso_agrupado[iso].append(p)
        else:
            paises_sem_iso.append(p)

    paises_titulares = []
    for iso, lista_p in paises_por_iso_agrupado.items():
        # Mantém o rótulo titular em português e exclui eventuais rótulos excedentes no mesmo país (admin_level 20)
        lista_p.sort(
            key=lambda item: (
                0 if normalizar_estrito(item["nome"]) == normalizar_estrito(item.get("nome_oficial_poligono", "")) else 1,
                len(item["nome"]),
            )
        )
        titular = lista_p[0]
        paises_titulares.append(titular)
        nomes_titular = {normalizar_estrito(v) for v in titular["variantes"]}
        for excedente in lista_p[1:]:
            if any(normalizar_estrito(v) in nomes_titular for v in excedente["variantes"]):
                continue
            for v in excedente["variantes"]:
                intrusos_por_level["20"].add(v)

    for p in paises_sem_iso:
        # Rótulo de nível 20 que não cai dentro de nenhum país/território da base Admin 0
        for v in p["variantes"]:
            intrusos_por_level["20"].add(v)

    for p in paises_titulares:
        iso = p["iso"]
        cap = wd_nacional_por_iso.get(iso)
        fonte = "wikidata"
        if not cap:
            for cn in cidades_v4:
                if cn["iso"] == iso and iso and cn["cap_tag"] in ("2", "country", "national", "capital", "true", "yes", "1"):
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

    # =========================================================================
    # 2) ADMIN_LEVEL 30..70: Base + Fronteiras + Conjunto Oficial por Nível
    # =========================================================================
    arvore_pais = defaultdict(lambda: {"iso": "", "niveis": defaultdict(list)})
    for reg in regioes_v4:
        nome_pais, iso = descobrir_pais(reg)
        if nome_pais:
            arvore_pais[nome_pais]["iso"] = iso
            arvore_pais[nome_pais]["niveis"][reg["adm_level"]].append(reg)

    for nome_pais, dados_pais in sorted(arvore_pais.items()):
        iso = dados_pais["iso"]
        niveis_dict = dados_pais["niveis"]
        mapa_wd = wd_subs_por_iso.get(iso, {})
        mapa_inst = wd_instancias_por_iso.get(iso, defaultdict(set))
        todas_subs_oficiais = mapa_inst.get("__TODAS_SUBS__", set())
        proximo_nivel_logico = 1

        for adm_lvl in ESCADA_ADMIN_V4:
            lista_regs = niveis_dict.get(adm_lvl, [])
            if not lista_regs:
                continue

            polys_lvl = fronteiras_prep.get(adm_lvl, [])

            # Passo A: Deduplicação topológica dentro da MESMA fronteira poligonal do nível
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

            candidatos_fronteira = []
            for fid, regs_na_fronteira in por_fronteira.items():
                fnorm = fid[2]
                regs_na_fronteira.sort(
                    key=lambda r: (
                        0 if any(normalizar(v) in todas_subs_oficiais or normalizar_estrito(v) in todas_subs_oficiais for v in r["variantes"]) else 1,
                        0 if fnorm and any(fnorm == normalizar(v) for v in r["variantes"]) else 1,
                        len(r["nome"]),
                    )
                )
                titular = regs_na_fronteira[0]
                candidatos_fronteira.append(titular)

                nomes_titular = {normalizar_estrito(v) for v in titular["variantes"]}
                for redundante in regs_na_fronteira[1:]:
                    if any(normalizar_estrito(v) in nomes_titular for v in redundante["variantes"]):
                        continue
                    for v in redundante["variantes"]:
                        intrusos_por_level[str(adm_lvl)].add(v)

            # Passo B: Confronto com o conjunto oficial daquele nível no país (ex.: 27 UFs no BR, 18 deptos em HN com Islas de la Bahía)
            # Identifica qual tipo de instância (QID) do Wikidata representa a maioria dos candidatos deste nível
            contagem_qids = defaultdict(int)
            reconhecidos_no_wd = 0
            for reg in candidatos_fronteira:
                cap = encontrar_capital_regiao(reg, mapa_wd, cidades_v4, iso)
                if cap and cap.get("qids"):
                    reconhecidos_no_wd += 1
                    for qid in cap["qids"]:
                        contagem_qids[qid] += 1
                elif any(normalizar(v) in todas_subs_oficiais or normalizar_estrito(v) in todas_subs_oficiais for v in reg["variantes"]):
                    reconhecidos_no_wd += 1

            qid_dominante = max(contagem_qids.items(), key=lambda x: x[1])[0] if contagem_qids else None
            conjunto_oficial_nivel = set()
            if qid_dominante and contagem_qids[qid_dominante] >= max(3, int(len(candidatos_fronteira) * 0.5)):
                conjunto_oficial_nivel = mapa_inst.get(qid_dominante, set())

            regs_validados_nivel = []
            for reg in candidatos_fronteira:
                eh_oficial_sub = any(
                    normalizar(v) in todas_subs_oficiais or normalizar_estrito(v) in todas_subs_oficiais
                    for v in reg["variantes"]
                )
                if conjunto_oficial_nivel:
                    # Quando o nível oficial é bem conhecido (ex.: 27 estados BR, 32 estados MX, 18 deptos HN),
                    # protege 100% das entidades oficiais daquele nível (incluindo Islas de la Bahía etc.)
                    # e exclui o que sobra (ex.: os 2 nomes extras dos 29 no Brasil, ou ilhotas no México)
                    pertence_ao_nivel = any(
                        normalizar(v) in conjunto_oficial_nivel or normalizar_estrito(v) in conjunto_oficial_nivel
                        for v in reg["variantes"]
                    )
                    if not pertence_ao_nivel and not eh_oficial_sub:
                        for v in reg["variantes"]:
                            intrusos_por_level[str(adm_lvl)].add(v)
                        continue
                regs_validados_nivel.append(reg)

            # Passo C: Atribuição de capitais (Níveis 1, 2 e 3)
            if proximo_nivel_logico > 3:
                continue
            if proximo_nivel_logico == 3 and len(regs_validados_nivel) > 150:
                continue

            pares_validos = []
            municipios_count = 0
            for reg in regs_validados_nivel:
                cap = encontrar_capital_regiao(reg, mapa_wd, cidades_v4, iso)
                if not cap:
                    continue
                if cap.get("eh_municipio"):
                    municipios_count += 1
                if proximo_nivel_logico == 3 and cap.get("eh_municipio"):
                    continue
                pares_validos.append((reg, cap))

            if len(pares_validos) == 0:
                continue

            if proximo_nivel_logico == 3 and municipios_count >= max(1, len(regs_validados_nivel) // 2):
                break

            nivel_atribuido = proximo_nivel_logico

            for reg, cap in pares_validos:
                chave_unica = (nivel_atribuido, normalizar(nome_pais), normalizar(cap["capital_nome"]))
                if chave_unica in vistos_cap:
                    continue
                vistos_cap.add(chave_unica)

                capitais_features.append({
                    "type": "Feature",
                    "properties": {
                        "id": f"cap_n{nivel_atribuido}_{len(capitais_features)}",
                        "nome": cap["capital_nome"],
                        "regiao": reg["nome"],
                        "pais": nome_pais,
                        "admin_level_origem": adm_lvl,
                        "nivel": nivel_atribuido,
                        "capital": nivel_atribuido + 1,
                        "fonte": "wikidata",
                    },
                    "geometry": {"type": "Point", "coordinates": [cap["lng"], cap["lat"]]},
                })

            proximo_nivel_logico += 1

    # Proteção final: nenhum nome titular de país pode constar na lista de bloqueio
    nomes_paises_titulares = {normalizar_estrito(p["nome"]) for p in paises_titulares}
    saida_intrusos = {}
    for lvl, nomes in intrusos_por_level.items():
        filtrados = sorted(n for n in nomes if normalizar_estrito(n) not in nomes_paises_titulares)
        if filtrados:
            saida_intrusos[lvl] = filtrados

    with open(ARQUIVO_INTRUSOS_SAIDA, "w", encoding="utf-8") as f_int:
        json.dump(saida_intrusos, f_int, ensure_ascii=False, indent=2)

    with open(ARQUIVO_CAPITAIS_SAIDA, "w", encoding="utf-8") as f_cap:
        json.dump({"type": "FeatureCollection", "features": capitais_features}, f_cap, ensure_ascii=False, separators=(",", ":"))

    total_intrusos = sum(len(v) for v in saida_intrusos.values())
    resumo = {n: sum(1 for f in capitais_features if f["properties"]["nivel"] == n) for n in (0, 1, 2, 3)}
    print(
        f"Concluído: {len(capitais_features)} capitais salvas em {ARQUIVO_CAPITAIS_SAIDA} {resumo} | "
        f"{total_intrusos} rótulos excedentes salvos em {ARQUIVO_INTRUSOS_SAIDA} (níveis 20..70).",
        flush=True,
    )


if __name__ == "__main__":
    executar()
