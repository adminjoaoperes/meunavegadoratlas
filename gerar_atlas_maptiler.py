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

ESCADA_ADMIN_V4 = [30, 40, 50, 60, 61, 70]

QIDS_MUNICIPIO = {
    "Q3184121", "Q484170", "Q2074737", "Q747074", "Q262166",
    "Q15284", "Q515", "Q3957", "Q13217644", "Q2555896", "Q3032114",
}

PALAVRAS_INVALIDAS_CAP = {
    "o", "a", "os", "as", "um", "uma", "de", "do", "da", "dos", "das",
    "em", "no", "na", "nos", "nas", "seu", "sua", "the", "and", "of", "in",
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
    req = urllib.request.Request(url, headers={"User-Agent": "AtlasMundialSeculoXXI/29.0 (https://minjoaoperes.github.io)"})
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


def extrair_admin_levels_do_filtro(filtro):
    if not filtro or not isinstance(filtro, list):
        return []
    texto = json.dumps(filtro)
    if "admin_level" not in texto:
        return []
    return sorted({int(m) for m in re.findall(r"\b(20|30|40|50|60|61|70|80)\b", texto)})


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

    levels_ativos_no_estilo = {20}
    source_layers_alvo = {"country_label", "state_label", "place", "place_label"}

    for layer in estilo.get("layers", []):
        if layer.get("type") != "symbol" or layer.get("source") != source_alvo:
            continue
        if (layer.get("layout") or {}).get("visibility", "visible") == "none":
            continue
        sl = layer.get("source-layer", "")
        if sl:
            source_layers_alvo.add(sl)
        for lv in extrair_admin_levels_do_filtro(layer.get("filter")):
            levels_ativos_no_estilo.add(lv)

    print(f"Fonte '{source_alvo}' selecionada | admin_levels ativos no estilo: {sorted(levels_ativos_no_estilo)}", flush=True)

    template = templates_por_source[source_alvo]
    paises_n0 = []
    subdivisoes_brutas = []
    capitais_nativas_v4 = []
    vistos = set()
    vistos_cap_v4 = set()

    for z in (4, 6):
        total = 2 ** z
        print(f"Extraindo tiles da fonte '{source_alvo}' no zoom {z}...", flush=True)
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
                    if sl_nome not in source_layers_alvo:
                        continue
                    extent = float(ldata.get("extent", 4096))
                    for feat in ldata.get("features", []):
                        geom = feat.get("geometry", {})
                        if geom.get("type") != "Point":
                            continue
                        props = feat.get("properties", {})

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
                        iso_pais = str(
                            props.get("iso_a2")
                            or props.get("iso3166_1_alpha_2")
                            or props.get("country")
                            or ""
                        ).upper().strip()

                        # 1) Coleta pontos de cidades/capitais nativos do MapTiler v4 (quando presentes)
                        cap_tag = props.get("capital")
                        cls = str(props.get("class") or "").lower()
                        if cap_tag is not None or cls in ("city", "town"):
                            cap_nivel_v4 = None
                            try:
                                cap_nivel_v4 = int(cap_tag) if cap_tag is not None else None
                            except Exception:
                                pass
                            chave_cv4 = (normalizar(nome), round(lat, 2), round(lng, 2))
                            if chave_cv4 not in vistos_cap_v4 and (cap_nivel_v4 is not None or cls == "city"):
                                vistos_cap_v4.add(chave_cv4)
                                capitais_nativas_v4.append({
                                    "nome": nome,
                                    "iso_pais": iso_pais,
                                    "capital_tag": cap_nivel_v4,
                                    "lat": lat,
                                    "lng": lng,
                                })

                        # 2) Coleta rótulos de regiões administrativas (admin_level 20..70)
                        adm_raw = props.get("admin_level")
                        adm_level = None
                        if adm_raw is not None:
                            try:
                                val = int(adm_raw)
                                adm_level = val * 10 if val < 10 else val
                            except Exception:
                                pass
                        elif sl_nome == "country_label" or cls == "country":
                            adm_level = 20

                        if adm_level is None:
                            continue
                        if adm_level != 20 and adm_level not in ESCADA_ADMIN_V4:
                            continue
                        if z == 4 and adm_level > 40:
                            continue
                        if z == 6 and adm_level == 20:
                            continue

                        chave = (adm_level, normalizar(nome), round(lat, 1), round(lng, 1))
                        if chave in vistos:
                            continue
                        vistos.add(chave)

                        item = {
                            "nome": nome,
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
        f"{len(capitais_nativas_v4)} cidades/capitais nativas v4.",
        flush=True,
    )
    return paises_n0, subdivisoes_brutas, capitais_nativas_v4


def buscar_capital_no_maptiler_v4(reg, capitais_nativas_v4, eh_pais):
    """
    Estágio 1: Verifica se o próprio MapTiler v4 já possui o ponto da capital daquela região.
    """
    nome_reg_norm = normalizar(reg["nome"])
    melhor = None
    melhor_dist = 999999.0

    for c in capitais_nativas_v4:
        if reg["iso_pais"] and c["iso_pais"] and reg["iso_pais"] != c["iso_pais"]:
            continue
        cap_tag = c.get("capital_tag")
        if eh_pais:
            if cap_tag != 2:
                continue
            raio_max = 1200.0
        else:
            if cap_tag is not None and cap_tag == 2:
                continue
            raio_max = 180.0

        d = distancia_km(reg["lat"], reg["lng"], c["lat"], c["lng"])
        if d > raio_max:
            continue

        # Prioriza capital com tag oficial (capital=3 ou 4) ou mesmo nome da região
        nome_bate = normalizar(c["nome"]) == nome_reg_norm
        if cap_tag in (3, 4, 5) or nome_bate:
            if d < melhor_dist:
                melhor_dist = d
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
            "User-Agent": "AtlasMundialSeculoXXI/29.0 (https://minjoaoperes.github.io)",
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


def geocodificar_cidade_web(nome_cidade, nome_pais, lat_ref, lng_ref):
    """Localiza no mapa (coordenadas exatas) a capital descoberta pela pesquisa na web."""
    q = f"{nome_cidade}, {nome_pais}".strip(", ")
    url = (
        "https://nominatim.openstreetmap.org/search?format=json&limit=3&accept-language=pt"
        f"&q={urllib.parse.quote(q)}"
    )
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "AtlasMundialSeculoXXI/29.0 (https://minjoaoperes.github.io)"})
        with urllib.request.urlopen(req, timeout=12) as resp:
            itens = json.loads(resp.read().decode("utf-8"))
        melhor_coord = None
        menor_d = 999999.0
        for it in itens:
            lat_c = round(float(it["lat"]), 5)
            lng_c = round(float(it["lon"]), 5)
            d = distancia_km(lat_ref, lng_ref, lat_c, lng_c)
            if d < menor_d and d <= 600.0:
                menor_d = d
                melhor_coord = (lat_c, lng_c)
        time.sleep(0.35)
        return melhor_coord
    except Exception:
        return None


def pesquisar_capital_na_web(nome_regiao, nome_pais, lat_ref, lng_ref):
    """
    Estágio 3: Quando não existe no MapTiler v4 nem no Wikidata P36,
    pega o nome do rótulo, pesquisa na web (Wikipedia PT/EN) e localiza a capital no mapa.
    """
    for lang in ("pt", "en"):
        termo = f"{nome_regiao} {nome_pais}".strip()
        url_search = (
            f"https://{lang}.wikipedia.org/w/api.php?action=query&list=search&srlimit=1&format=json"
            f"&srsearch={urllib.parse.quote(termo)}"
        )
        try:
            req = urllib.request.Request(url_search, headers={"User-Agent": "AtlasMundialSeculoXXI/29.0"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                dados = json.loads(resp.read().decode("utf-8"))
            hits = dados.get("query", {}).get("search", [])
            if not hits:
                continue
            titulo = hits[0].get("title", "")
            if not titulo:
                continue

            url_sum = f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/" + urllib.parse.quote(titulo.replace(" ", "_"))
            req_s = urllib.request.Request(url_sum, headers={"User-Agent": "AtlasMundialSeculoXXI/29.0"})
            with urllib.request.urlopen(req_s, timeout=10) as resp_s:
                resumo = json.loads(resp_s.read().decode("utf-8"))
            texto = resumo.get("extract") or ""

            padroes = [
                r"(?:capital|sede|chef-lieu|headquarters|administrative\s+centre|seat)\s+(?:is|é|em|in|:)\s+([A-ZÀ-Ú][a-zà-ÿA-ZÀ-Ú\-]{2,28}(?:\s+[A-ZÀ-Úa-zà-ÿ\-]{2,24})?)",
                r"(?:whose\s+capital\s+is|com\s+capital\s+em|tem\s+como\s+capital)\s+([A-ZÀ-Ú][a-zà-ÿA-ZÀ-Ú\-]{2,28}(?:\s+[A-ZÀ-Úa-zà-ÿ\-]{2,24})?)",
            ]
            for padrao in padroes:
                m = re.search(padrao, texto)
                if m:
                    cand = m.group(1).strip(" .,;()")
                    if cand.lower() not in PALAVRAS_INVALIDAS_CAP and len(cand) >= 3:
                        coords = geocodificar_cidade_web(cand, nome_pais, lat_ref, lng_ref)
                        if coords:
                            return {
                                "tem_capital": True,
                                "eh_municipio": False,
                                "capital_nome": cand,
                                "lat": coords[0],
                                "lng": coords[1],
                                "fonte": f"web_{lang}",
                            }
        except Exception:
            continue
    return None


def resolver_capital_completa(reg, nome_pais, eh_pais, capitais_nativas_v4, cache_wd):
    """
    Pipeline completo exigido:
    1) Tenta ler a capital diretamente do MapTiler v4
    2) Se não tiver no v4, consulta Wikidata (P36 + P625) pelo nome do rótulo
    3) Se ainda não encontrar, pesquisa na web (Wikipedia + Nominatim) e localiza no mapa
    """
    chave = f"{'P' if eh_pais else 'S'}|{normalizar(reg['nome'])}|{normalizar(nome_pais)}"
    if chave in cache_wd:
        return cache_wd[chave]

    # Estágio 1: MapTiler v4
    res_v4 = buscar_capital_no_maptiler_v4(reg, capitais_nativas_v4, eh_pais)
    if res_v4 and res_v4.get("tem_capital"):
        cache_wd[chave] = res_v4
        return res_v4

    # Estágio 2: Wikidata (P36 + P625)
    termo_busca = reg["nome"] if eh_pais else f"{reg['nome']} {nome_pais}".strip()
    url_api = (
        "https://www.wikidata.org/w/api.php?action=wbsearchentities&format=json&language=pt&uselang=pt"
        f"&limit=3&search={urllib.parse.quote(termo_busca)}"
    )
    qids = []
    try:
        req = urllib.request.Request(url_api, headers={"User-Agent": "AtlasMundialSeculoXXI/29.0"})
        with urllib.request.urlopen(req, timeout=12) as resp:
            data_s = json.loads(resp.read().decode("utf-8"))
        qids = [item["id"] for item in data_s.get("search", []) if item.get("id")]
    except Exception:
        pass

    resultado = {"tem_capital": False, "eh_municipio": False}
    if qids:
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
                        resultado["fonte"] = "wikidata"
                        break
        time.sleep(0.1)

    # Estágio 3: Se não é município e ainda não achou no v4 nem no Wikidata, pesquisa na web e localiza no mapa
    if not resultado["tem_capital"] and not resultado["eh_municipio"]:
        res_web = pesquisar_capital_na_web(reg["nome"], nome_pais, reg["lat"], reg["lng"])
        if res_web and res_web.get("tem_capital"):
            resultado = res_web

    cache_wd[chave] = resultado
    return resultado


def gerar_capitais_em_cascata_dinamica():
    paises_n0, subdivisoes_brutas, capitais_nativas_v4 = extrair_dados_planet_v4(MAPTILER_STYLE_URL)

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
    for sub in subdivisoes_brutas:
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
