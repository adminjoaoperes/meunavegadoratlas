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

# ==============================================================================
# CONFIGURAÇÃO: Cole aqui a URL do seu style.json publicado no MapTiler
# (Ex.: "https://api.maptiler.com/maps/SEU_MAP_ID/style.json?key=SUA_CHAVE")
# ==============================================================================
MAPTILER_STYLE_URL = "https://api.maptiler.com/maps/01a236a5-c330-7750-ac7a-b7880efc4bfc/style.json?key=ioli7P5LedAxlBu2ayny"

PASTA_SAIDA = "data"
ARQUIVO_ROTULOS_SAIDA = os.path.join(PASTA_SAIDA, "rotulos_admin.geojson")
ARQUIVO_CAPITAIS_SAIDA = os.path.join(PASTA_SAIDA, "capitais.geojson")
ARQUIVO_CACHE_WIKIDATA = "_cache_wikidata_capitais.json"

WIKIDATA_SPARQL_URL = "https://query.wikidata.org/sparql"

QIDS_MUNICIPIO = {
    "Q3184121", "Q484170", "Q2074737", "Q747074", "Q262166",
    "Q15284", "Q515", "Q3957", "Q13217644", "Q2555896", "Q3032114",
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


def baixar_bytes(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "AtlasMundialSeculoXXI/26.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if raw[:2] == b"\x1f\x8b":
            return gzip.decompress(raw)
        return raw


def baixar_json(url, timeout=20):
    return json.loads(baixar_bytes(url, timeout=timeout).decode("utf-8"))


def tile_para_lnglat(x, y, z, px, py, extent=4096.0):
    n = 2.0 ** z
    tx = x + (px / extent)
    ty = y + (1.0 - (py / extent))  # mapbox-vector-tile usa origem Y invertida por padrão
    lng = (tx / n) * 360.0 - 180.0
    lat_rad = math.atan(math.sinh(math.pi * (1.0 - 2.0 * (ty / n))))
    lat = math.degrees(lat_rad)
    return round(lng, 5), round(lat, 5)


def converter_geometria_mvt(geom_dict, z, x, y, extent=4096.0):
    gtype = geom_dict.get("type")
    coords = geom_dict.get("coordinates", [])
    if gtype == "Point":
        lng, lat = tile_para_lnglat(x, y, z, coords[0], coords[1], extent)
        return {"type": "Point", "coordinates": [lng, lat]}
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


def descobrir_tiles_do_estilo(style_url):
    print("Lendo style.json publicado no MapTiler...", flush=True)
    estilo = baixar_json(style_url)
    parsed = urllib.parse.urlparse(style_url)
    qs = urllib.parse.parse_qs(parsed.query)
    api_key = qs.get("key", [""])[0]

    tile_templates = []
    for src_nome, src_def in estilo.get("sources", {}).items():
        if src_def.get("type") != "vector":
            continue
        if "tiles" in src_def:
            tile_templates.extend(src_def["tiles"])
        elif "url" in src_def:
            tilejson_url = src_def["url"]
            if api_key and "key=" not in tilejson_url:
                sep = "&" if "?" in tilejson_url else "?"
                tilejson_url = f"{tilejson_url}{sep}key={api_key}"
            try:
                tj = baixar_json(tilejson_url)
                tile_templates.extend(tj.get("tiles", []))
            except Exception as e:
                print(f"Aviso ao ler TileJSON ({src_nome}): {e}", flush=True)

    return estilo, tile_templates


def mapear_nivel_feature(props, layer_id=""):
    """Converte as propriedades do MapTiler Planet v4 / OpenMapTiles para os níveis 0, 1, 2, 3."""
    if "nivel" in props:
        try:
            return int(props["nivel"])
        except Exception:
            pass

    adm = props.get("admin_level")
    if adm is not None:
        try:
            adm_i = int(adm)
            if adm_i == 2:
                return 0
            if adm_i in (3, 4):
                return 1
            if adm_i in (5, 6):
                return 2
            if adm_i in (7, 8):
                return 3
        except Exception:
            pass

    classe = str(props.get("class") or props.get("type") or layer_id).lower()
    if "country" in classe or "pais" in classe or "nivel 0" in classe or "nível 0" in classe:
        return 0
    if "state" in classe or "province" in classe or "region" in classe or "nivel 1" in classe or "nível 1" in classe:
        return 1
    if "county" in classe or "department" in classe or "district" in classe or "nivel 2" in classe or "nível 2" in classe:
        return 2
    if "municip" in classe or "commune" in classe or "nivel 3" in classe or "nível 3" in classe:
        return 3
    return -1


def extrair_dados_maptiler(style_url):
    estilo, tile_templates = descobrir_tiles_do_estilo(style_url)
    if not tile_templates:
        raise RuntimeError("Nenhuma fonte vetorial (vector tiles) encontrada no style.json informado.")

    template_principal = tile_templates[0]
    print(f"Fonte vetorial identificada: {template_principal.split('?')[0]}", flush=True)

    # Zoom 4 captura países e estados/províncias; Zoom 6 captura subdivisões de nível 2 e 3
    zooms_extracao = [4, 6]
    rotulos_coletados = []
    poligonos_agrupados = defaultdict(list)
    vistos_rotulos = set()

    for z in zooms_extracao:
        total_tiles = 2 ** z
        print(f"Extraindo vector tiles no zoom {z} ({total_tiles}x{total_tiles})...", flush=True)
        for x in range(total_tiles):
            for y in range(total_tiles):
                url_tile = (
                    template_principal.replace("{z}", str(z))
                    .replace("{x}", str(x))
                    .replace("{y}", str(y))
                )
                try:
                    raw = baixar_bytes(url_tile, timeout=12)
                    if not raw:
                        continue
                    decoded = mapbox_vector_tile.decode(raw)
                except Exception:
                    continue

                for src_layer, layer_data in decoded.items():
                    extent = float(layer_data.get("extent", 4096))
                    for feat in layer_data.get("features", []):
                        props = feat.get("properties", {})
                        geom_raw = feat.get("geometry", {})
                        gtype = geom_raw.get("type")
                        nivel = mapear_nivel_feature(props, src_layer)
                        if nivel not in (0, 1, 2, 3):
                            continue

                        nome = str(
                            props.get("name:pt")
                            or props.get("name_pt")
                            or props.get("nome")
                            or props.get("name")
                            or ""
                        ).strip()

                        if gtype == "Point" and nome:
                            geom_conv = converter_geometria_mvt(geom_raw, z, x, y, extent)
                            if not geom_conv:
                                continue
                            lng, lat = geom_conv["coordinates"]
                            chave_r = (nivel, normalizar(nome), round(lat, 1), round(lng, 1))
                            if chave_r in vistos_rotulos:
                                continue
                            vistos_rotulos.add(chave_r)
                            rotulos_coletados.append({
                                "type": "Feature",
                                "properties": {
                                    "id": f"mt_r{nivel}_{len(rotulos_coletados)}",
                                    "nome": nome.upper(),
                                    "pais": str(props.get("iso_a2") or props.get("country") or props.get("pais") or "").upper(),
                                    "nivel": nivel,
                                },
                                "geometry": geom_conv,
                            })

                        elif gtype in ("Polygon", "MultiPolygon"):
                            geom_conv = converter_geometria_mvt(geom_raw, z, x, y, extent)
                            if not geom_conv:
                                continue
                            try:
                                shp = shape(geom_conv)
                                if not shp.is_empty:
                                    chave_p = (nivel, normalizar(nome) or f"anon_{x}_{y}")
                                    poligonos_agrupados[chave_p].append((nome, props, shp))
                            except Exception:
                                pass

    poligonos_features = []
    for (nivel, chave_nome), lista_p in poligonos_agrupados.items():
        nome_ref, props_ref, _ = lista_p[0]
        try:
            geom_unida = unary_union([item[2].buffer(0) for item in lista_p])
            if geom_unida.is_empty:
                continue
            poligonos_features.append({
                "type": "Feature",
                "properties": {
                    "id": f"poly_n{nivel}_{len(poligonos_features)}",
                    "nome": nome_ref,
                    "pais": str(props_ref.get("iso_a2") or props_ref.get("country") or props_ref.get("pais") or "").upper(),
                    "nivel": nivel,
                },
                "geometry": json.loads(json.dumps(geom_unida.__geo_interface__)),
            })
        except Exception:
            continue

    print(
        f"Extração MapTiler concluída: {len(rotulos_coletados)} rótulos e {len(poligonos_features)} polígonos extraídos.",
        flush=True,
    )
    return {"type": "FeatureCollection", "features": poligonos_features}, {"type": "FeatureCollection", "features": rotulos_coletados}


def consultar_wikidata_sparql(query):
    url = f"{WIKIDATA_SPARQL_URL}?format=json&query={urllib.parse.quote(query)}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "AtlasMundialSeculoXXI/26.0 (https://minjoaoperes.github.io)",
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


def buscar_capital_wikidata(nome_regiao, nome_pais, nivel, cache_wd):
    chave = f"{nivel}|{normalizar(nome_regiao)}|{normalizar(nome_pais)}"
    if chave in cache_wd:
        return cache_wd[chave]

    termo_busca = nome_regiao if nivel == 0 else f"{nome_regiao} {nome_pais}".strip()
    url_api = (
        "https://www.wikidata.org/w/api.php?action=wbsearchentities&format=json&language=pt&uselang=pt"
        f"&limit=3&search={urllib.parse.quote(termo_busca)}"
    )
    qids = []
    try:
        req = urllib.request.Request(url_api, headers={"User-Agent": "AtlasMundialSeculoXXI/26.0"})
        with urllib.request.urlopen(req, timeout=12) as resp:
            data_s = json.loads(resp.read().decode("utf-8"))
        qids = [item["id"] for item in data_s.get("search", []) if item.get("id")]
    except Exception:
        pass

    if not qids:
        res_vazio = {"tem_capital": False, "eh_municipio": False}
        cache_wd[chave] = res_vazio
        return res_vazio

    valores_qid = " ".join(f"wd:{q}" for q in qids)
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
                    resultado["tem_capital"] = True
                    resultado["capital_nome"] = cap_nome
                    resultado["lng"] = round(float(m.group(1)), 5)
                    resultado["lat"] = round(float(m.group(2)), 5)
                    break

    cache_wd[chave] = resultado
    time.sleep(0.12)
    return resultado


def auditar_e_gerar():
    os.makedirs(PASTA_SAIDA, exist_ok=True)
    poligonos_gj, rotulos_gj = extrair_dados_maptiler(MAPTILER_STYLE_URL)

    cache_wd = {}
    if os.path.exists(ARQUIVO_CACHE_WIKIDATA):
        try:
            with open(ARQUIVO_CACHE_WIKIDATA, "r", encoding="utf-8") as f:
                cache_wd = json.load(f)
        except Exception:
            cache_wd = {}

    # 1. Cruzamento espacial: detectar rótulos intrusos no mesmo polígono e mesmo nível
    poligonos_por_nivel = defaultdict(list)
    for idx, feat in enumerate(poligonos_gj["features"]):
        props = feat["properties"]
        nivel = int(props["nivel"])
        geom = shape(feat["geometry"])
        if not geom.is_empty:
            poligonos_por_nivel[nivel].append({
                "poly_id": props["id"],
                "nome": props["nome"],
                "pais": props["pais"],
                "nivel": nivel,
                "geom": geom,
                "prep": prep(geom),
                "centroide": geom.representative_point(),
            })

    rotulos_no_poligono = defaultdict(list)
    rotulos_features = rotulos_gj["features"]

    for r_idx, r_feat in enumerate(rotulos_features):
        nivel = int(r_feat["properties"]["nivel"])
        lng, lat = r_feat["geometry"]["coordinates"]
        pt = Point(lng, lat)
        for p in poligonos_por_nivel.get(nivel, []):
            if p["prep"].contains(pt):
                rotulos_no_poligono[(nivel, p["poly_id"])].append((r_idx, p, pt))
                break

    indices_intrusos = set()
    poligono_por_rotulo = {}

    for (nivel, poly_id), candidatos in rotulos_no_poligono.items():
        poly_info = candidatos[0][1]
        if len(candidatos) == 1:
            poligono_por_rotulo[candidatos[0][0]] = poly_info
            continue

        nome_poly_norm = normalizar(poly_info["nome"])
        melhor_idx = None
        melhor_score = None
        for r_idx, _, pt in candidatos:
            nome_rot_norm = normalizar(rotulos_features[r_idx]["properties"]["nome"])
            match_nome = 0 if (nome_poly_norm and nome_rot_norm == nome_poly_norm) else 1
            score = (match_nome, pt.distance(poly_info["centroide"]))
            if melhor_score is None or score < melhor_score:
                melhor_score = score
                melhor_idx = r_idx

        for r_idx, _, _ in candidatos:
            if r_idx == melhor_idx:
                poligono_por_rotulo[r_idx] = poly_info
            else:
                indices_intrusos.add(r_idx)

    rotulos_limpos = []
    for r_idx, r_feat in enumerate(rotulos_features):
        r_feat["properties"]["intruso"] = r_idx in indices_intrusos
        rotulos_limpos.append(r_feat)

    with open(ARQUIVO_ROTULOS_SAIDA, "w", encoding="utf-8") as f_rot:
        json.dump({"type": "FeatureCollection", "features": rotulos_limpos}, f_rot, ensure_ascii=False, separators=(",", ":"))

    # 2. Mapeia países (nível 0) para contexto das subdivisões
    nome_pais_por_cod = {}
    contagem_n3_por_pais = defaultdict(int)
    for feat in rotulos_limpos:
        p = feat["properties"]
        if p.get("intruso"):
            continue
        cod = p.get("pais", "")
        if p["nivel"] == 0 and cod:
            nome_pais_por_cod[cod] = p["nome"]
        elif p["nivel"] == 3 and cod:
            contagem_n3_por_pais[cod] += 1

    # 3. Busca capitais oficiais via Wikidata e classifica azul escuro (0) vs vermelha (1..3)
    capitais_features = []
    vistos_cap = set()

    for r_idx, feat in enumerate(rotulos_limpos):
        props = feat["properties"]
        if props.get("intruso"):
            continue

        nivel = int(props["nivel"])
        nome_regiao = props["nome"]
        cod_pais = props.get("pais", "")
        nome_pais = nome_pais_por_cod.get(cod_pais, cod_pais)

        # Trava de Nível 3 municipal
        if nivel == 3 and contagem_n3_por_pais.get(cod_pais, 0) > 150:
            continue

        info_cap = buscar_capital_wikidata(nome_regiao, nome_pais, nivel, cache_wd)
        if nivel == 3 and info_cap.get("eh_municipio"):
            continue
        if not info_cap.get("tem_capital"):
            continue

        cap_nome = info_cap["capital_nome"]
        cap_lng = info_cap["lng"]
        cap_lat = info_cap["lat"]

        chave_dedup = (cod_pais, nivel, normalizar(nome_regiao), normalizar(cap_nome))
        if chave_dedup in vistos_cap:
            continue
        vistos_cap.add(chave_dedup)

        eh_nacional = nivel == 0
        capitais_features.append({
            "type": "Feature",
            "properties": {
                "id": f"cap_n{nivel}_{len(capitais_features)}",
                "nome": cap_nome,
                "regiao": nome_regiao,
                "pais": cod_pais,
                "nivel": nivel,
                "capital": nivel + 1,
                "tipo_capital": "nacional" if eh_nacional else "regional",
            },
            "geometry": {
                "type": "Point",
                "coordinates": [cap_lng, cap_lat],
            },
        })

    with open(ARQUIVO_CACHE_WIKIDATA, "w", encoding="utf-8") as f_wd:
        json.dump(cache_wd, f_wd, ensure_ascii=False)

    with open(ARQUIVO_CAPITAIS_SAIDA, "w", encoding="utf-8") as f_cap:
        json.dump({"type": "FeatureCollection", "features": capitais_features}, f_cap, ensure_ascii=False, separators=(",", ":"))

    print(
        f"Finalizado: {len(rotulos_limpos)} rótulos ({len(indices_intrusos)} intrusos ocultados) | "
        f"{len(capitais_features)} capitais salvas.",
        flush=True,
    )


if __name__ == "__main__":
    auditar_e_gerar()
