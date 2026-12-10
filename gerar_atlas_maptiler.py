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

MAPTILER_STYLE_URL = "https://api.maptiler.com/maps/01a236a5-c330-7750-ac7a-b7880efc4bfc/style.json?key=ioli7P5LedAxlBu2ayny"

ARQUIVO_CAPITAIS_SAIDA = "capitais.geojson"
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
    req = urllib.request.Request(url, headers={"User-Agent": "AtlasMundialSeculoXXI/27.1"})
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


def inferir_nivel_camada_estilo(layer):
    """Identifica o nível (0, 1, 2, 3) a partir do ID da camada, source-layer ou filtro no MapTiler."""
    if layer.get("type") != "symbol":
        return -1

    lid = (layer.get("id") or "").lower()
    src_layer = (layer.get("source-layer") or "").lower()
    filtro_str = json.dumps(layer.get("filter") or [], ensure_ascii=False).lower()
    texto_busca = f"{lid} {filtro_str}"

    if any(p in lid for p in ("rio", "river", "ocean", "mar", "monte", "peak", "paralelo", "water", "road", "poi", "airport")):
        return -1

    if any(k in texto_busca for k in ("nivel 0", "nível 0", "nivel_0", "level 0", "pais", "país", '"country"', '"admin_level", 2', '"admin_level", "2"')):
        return 0

    if any(k in texto_busca for k in ("nivel 1", "nível 1", "nivel_1", "level 1", "estado", "provincia", "província", "primeiro", '"state"', '"province"', '"region"', '"admin_level", 4', '"admin_level", "4"')):
        return 1

    if any(k in texto_busca for k in ("nivel 2", "nível 2", "nivel_2", "level 2", "segundo", "departamento", "distrito", '"county"', '"district"', '"admin_level", 5', '"admin_level", 6', '"admin_level", "5"', '"admin_level", "6"')):
        return 2

    if any(k in texto_busca for k in ("nivel 3", "nível 3", "nivel_3", "level 3", "terceiro", '"municipality"', '"commune"', '"admin_level", 7', '"admin_level", 8', '"admin_level", "7"', '"admin_level", "8"')):
        return 3

    if src_layer in ("place", "place_label", "administrative", "administrative_label") and not any(
        c in lid for c in ("city", "town", "village", "cidade", "vila", "bairro", "suburb")
    ):
        return 99

    return -1


def avaliar_filtro_basico(filtro, props):
    """Avalia filtros simples do MapLibre/MapTiler (==, !=, in, !in, all, any) sobre as propriedades do feature."""
    if not filtro or not isinstance(filtro, list):
        return True
    op = filtro[0]
    if op == "all":
        return all(avaliar_filtro_basico(sub, props) for sub in filtro[1:])
    if op == "any":
        return any(avaliar_filtro_basico(sub, props) for sub in filtro[1:])
    if op == "==" and len(filtro) == 3:
        campo = filtro[1][1] if isinstance(filtro[1], list) else filtro[1]
        return str(props.get(campo, "")) == str(filtro[2])
    if op == "!=" and len(filtro) == 3:
        campo = filtro[1][1] if isinstance(filtro[1], list) else filtro[1]
        return str(props.get(campo, "")) != str(filtro[2])
    if op == "in" and len(filtro) >= 3:
        campo = filtro[1][1] if isinstance(filtro[1], list) else filtro[1]
        vals = [str(v) for v in (filtro[2] if isinstance(filtro[2], list) else filtro[2:])]
        return str(props.get(campo, "")) in vals
    if op == "!in" and len(filtro) >= 3:
        campo = filtro[1][1] if isinstance(filtro[1], list) else filtro[1]
        vals = [str(v) for v in (filtro[2] if isinstance(filtro[2], list) else filtro[2:])]
        return str(props.get(campo, "")) not in vals
    return True


def extrair_regioes_das_camadas_maptiler(style_url):
    print("Lendo camadas de rótulos configuradas no seu estilo MapTiler...", flush=True)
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

    regras_por_source = defaultdict(list)
    print("Camadas 'symbol' encontradas no style.json:", flush=True)
    for layer in estilo.get("layers", []):
        if layer.get("type") != "symbol":
            continue
        lid = layer.get("id")
        src = layer.get("source")
        src_layer = layer.get("source-layer")
        vis = (layer.get("layout") or {}).get("visibility", "visible")
        print(f"  [symbol] id='{lid}' | source='{src}' | source-layer='{src_layer}' | vis='{vis}' | filter={layer.get('filter')}", flush=True)

        if vis == "none":
            continue
        nivel = inferir_nivel_camada_estilo(layer)
        if nivel != -1 and src in templates_por_source and src_layer:
            print(f"    => SELECIONADA: '{lid}' -> Nível {nivel}", flush=True)
            regras_por_source[src].append({
                "id": lid,
                "source_layer": src_layer,
                "nivel": nivel,
                "filter": layer.get("filter"),
            })

    regioes = []
    vistos = set()

    for src_nome, regras in regras_por_source.items():
        template = templates_por_source[src_nome]
        for z in (4, 6):
            total = 2 ** z
            print(f"Lendo tiles de '{src_nome}' no zoom {z}...", flush=True)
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

                    for regra in regras:
                        if z == 4 and regra["nivel"] not in (0, 1, 99):
                            continue
                        if z == 6 and regra["nivel"] == 0:
                            continue
                        ldata = decoded.get(regra["source_layer"])
                        if not ldata:
                            continue
                        extent = float(ldata.get("extent", 4096))
                        for feat in ldata.get("features", []):
                            geom = feat.get("geometry", {})
                            if geom.get("type") != "Point":
                                continue
                            props = feat.get("properties", {})
                            if not avaliar_filtro_basico(regra["filter"], props):
                                continue

                            nivel_ponto = regra["nivel"]
                            if nivel_ponto == 99:
                                cls = str(props.get("class") or "").lower()
                                adm = str(props.get("admin_level") or "")
                                if cls == "country" or adm == "2":
                                    nivel_ponto = 0
                                elif cls in ("state", "province", "region") or adm in ("3", "4"):
                                    nivel_ponto = 1
                                elif cls in ("county", "district") or adm in ("5", "6"):
                                    nivel_ponto = 2
                                elif adm in ("7", "8"):
                                    nivel_ponto = 3
                                else:
                                    continue

                            if z == 4 and nivel_ponto > 1:
                                continue
                            if z == 6 and nivel_ponto == 0:
                                continue

                            nome = str(
                                props.get("name:pt")
                                or props.get("name_pt")
                                or props.get("name")
                                or props.get("name:en")
                                or ""
                            ).strip()
                            if not nome:
                                continue

                            lng, lat = tile_para_lnglat(x, y, z, geom["coordinates"][0], geom["coordinates"][1], extent)
                            chave = (nivel_ponto, normalizar(nome), round(lat, 1), round(lng, 1))
                            if chave in vistos:
                                continue
                            vistos.add(chave)

                            regioes.append({
                                "nome": nome,
                                "pais": str(props.get("iso_a2") or props.get("country") or "").upper(),
                                "nivel": nivel_ponto,
                                "lat": lat,
                                "lng": lng,
                            })

    print(f"Total de rótulos lidos do seu estilo MapTiler: {len(regioes)}", flush=True)
    return regioes


def consultar_wikidata_sparql(query):
    url = f"{WIKIDATA_SPARQL_URL}?format=json&query={urllib.parse.quote(query)}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "AtlasMundialSeculoXXI/27.1 (https://minjoaoperes.github.io)",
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
        req = urllib.request.Request(url_api, headers={"User-Agent": "AtlasMundialSeculoXXI/27.1"})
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


def gerar_apenas_capitais():
    regioes = extrair_regioes_das_camadas_maptiler(MAPTILER_STYLE_URL)

    cache_wd = {}
    if os.path.exists(ARQUIVO_CACHE_WIKIDATA):
        try:
            with open(ARQUIVO_CACHE_WIKIDATA, "r", encoding="utf-8") as f:
                cache_wd = json.load(f)
        except Exception:
            cache_wd = {}

    paises_n0 = [r for r in regioes if r["nivel"] == 0]
    contagem_n3_por_pais = defaultdict(int)

    def resolver_nome_pais(reg):
        if reg["pais"]:
            for p in paises_n0:
                if p["pais"] == reg["pais"]:
                    return p["nome"]
        melhor_nome = ""
        menor_d = 999999.0
        for p in paises_n0:
            d = math.hypot(reg["lat"] - p["lat"], reg["lng"] - p["lng"])
            if d < menor_d:
                menor_d = d
                melhor_nome = p["nome"]
        return melhor_nome

    for r in regioes:
        if r["nivel"] == 3:
            pnome = resolver_nome_pais(r)
            contagem_n3_por_pais[pnome] += 1

    capitais_features = []
    vistos_cap = set()

    for reg in regioes:
        nivel = reg["nivel"]
        nome_regiao = reg["nome"]
        nome_pais = "" if nivel == 0 else resolver_nome_pais(reg)

        if nivel == 3 and contagem_n3_por_pais.get(nome_pais, 0) > 150:
            continue

        info_cap = buscar_capital_wikidata(nome_regiao, nome_pais, nivel, cache_wd)
        if nivel == 3 and info_cap.get("eh_municipio"):
            continue
        if not info_cap.get("tem_capital"):
            continue

        cap_nome = info_cap["capital_nome"]
        chave_dedup = (nivel, normalizar(nome_pais), normalizar(nome_regiao), normalizar(cap_nome))
        if chave_dedup in vistos_cap:
            continue
        vistos_cap.add(chave_dedup)

        capitais_features.append({
            "type": "Feature",
            "properties": {
                "id": f"cap_n{nivel}_{len(capitais_features)}",
                "nome": cap_nome,
                "regiao": nome_regiao,
                "pais": nome_pais,
                "nivel": nivel,
                "capital": nivel + 1,
            },
            "geometry": {
                "type": "Point",
                "coordinates": [info_cap["lng"], info_cap["lat"]],
            },
        })

    with open(ARQUIVO_CACHE_WIKIDATA, "w", encoding="utf-8") as f_wd:
        json.dump(cache_wd, f_wd, ensure_ascii=False)

    with open(ARQUIVO_CAPITAIS_SAIDA, "w", encoding="utf-8") as f_cap:
        json.dump({"type": "FeatureCollection", "features": capitais_features}, f_cap, ensure_ascii=False, separators=(",", ":"))

    resumo = {n: sum(1 for f in capitais_features if f["properties"]["nivel"] == n) for n in (0, 1, 2, 3)}
    print(f"Concluído: {len(capitais_features)} capitais salvas em {ARQUIVO_CAPITAIS_SAIDA} {resumo}.", flush=True)


if __name__ == "__main__":
    gerar_apenas_capitais()
