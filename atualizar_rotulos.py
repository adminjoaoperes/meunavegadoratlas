Aqui está o código completo do atualizar_rotulos.py direto no chat para você copiar:
import io
import json
import math
import re
import socket
import time
import unicodedata
import urllib.parse
import urllib.request
import zipfile
from collections import defaultdict

from shapely.geometry import MultiLineString, Point, shape
from shapely.ops import polygonize, unary_union
from shapely.strtree import STRtree

# Garante que nenhuma conexão TCP trave indefinidamente no GitHub Actions
socket.setdefaulttimeout(50)

URL_GEONAMES = "https://download.geonames.org/export/dump/allCountries.zip"
URL_WIKIDATA_SPARQL = "https://query.wikidata.org/sparql"
URL_GEOBOUNDARIES_ADM0 = "https://github.com/wmgeolab/geoBoundaries/raw/main/releaseData/CGAZ/geoBoundariesCGAZ_ADM0.geojson"
OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]
ARQUIVO_SAIDA = "rotulos_admin.geojson"
ARQUIVO_CACHE_CASCATA = "_cascata_fronteiras.json"


def normalizar_nome(texto):
    if not texto:
        return ""
    texto = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    texto = re.sub(r"\s*\([^)]*\)", "", texto)
    texto = re.sub(
        r"^(Wilaya|Provincia|Province|Estado|Region|Prefecture|Oblast|Distrito|Departement|Departamento|Department|Cercle|Governorate|Gouvernorat|Comuna|Commune|Municipio|Municipality|County|Condado|Arrondissement)\s+(de\s+la|de\s+las|de\s+los|de|del|do|da|dos|das|des|du|of|d')?\s*",
        "",
        texto,
        flags=re.IGNORECASE,
    )
    texto = re.sub(
        r"\s+(Province|Provincia|State|Estado|Region|Prefecture|Oblast|District|Distrito|Department|Departamento|Departement|Governorate|County|Condado|Commune|Comuna|Arrondissement|ili|Buyuksehir Belediyesi)$",
        "",
        texto,
        flags=re.IGNORECASE,
    )
    return re.sub(r"[^a-z0-9]", "", texto.lower()).replace("k", "c").replace("y", "i")


def distancia_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def limpar_prefixo_exibicao(texto):
    if not texto:
        return ""
    limpo = re.sub(
        r"^(Região|Region|Région|Wilaya|Provincia|Província|Province|Estado|Département|Departamento|Department|Governorate|Gouvernorat|Arrondissement)\s+(de\s+la|de\s+las|de\s+los|de|del|do|da|dos|das|des|du|of|d')?\s*",
        "",
        texto,
        flags=re.IGNORECASE,
    ).strip()
    limpo = re.sub(
        r"\s+(Province|Província|Provincia|State|Estado|Region|Região|Région|Department|Departamento|Département|Governorate|County|District|Distrito|Prefecture|Oblast|Arrondissement)$",
        "",
        limpo,
        flags=re.IGNORECASE,
    ).strip()
    return limpo or texto


def transliterar_para_portugues(texto):
    if not texto:
        return ""
    t = limpar_prefixo_exibicao(texto)

    substituicoes_palavras = [
        (r"\bNorth\b", "Norte"),
        (r"\bSouth\b", "Sul"),
        (r"\bEast\b", "Leste"),
        (r"\bWest\b", "Oeste"),
        (r"\bNortheast\b", "Nordeste"),
        (r"\bNorthwest\b", "Noroeste"),
        (r"\bSoutheast\b", "Sudeste"),
        (r"\bSouthwest\b", "Sudoeste"),
        (r"\bCentral\b", "Central"),
        (r"\bNorthern\b", "Setentrional"),
        (r"\bSouthern\b", "Meridional"),
        (r"\bEastern\b", "Oriental"),
        (r"\bWestern\b", "Ocidental"),
        (r"\bUpper\b", "Alto"),
        (r"\bLower\b", "Baixo"),
        (r"\bGreater\b", "Grande"),
        (r"\bNew\b", "Nova"),
        (r"\bOld\b", "Velha"),
        (r"\bSaint\b", "São"),
        (r"\bSt\.\b", "São"),
        (r"\bMount\b", "Monte"),
        (r"\bCape\b", "Cabo"),
        (r"\bBay\b", "Baía"),
        (r"\bGulf\b", "Golfo"),
        (r"\bPort\b", "Porto"),
        (r"\bIsland\b", "Ilha"),
        (r"\bIslands\b", "Ilhas"),
        (r"\bCoast\b", "Costa"),
        (r"\bValley\b", "Vale"),
        (r"\bMountain\b", "Montanha"),
        (r"\bMountains\b", "Montanhas"),
        (r"\bLake\b", "Lago"),
        (r"\bRiver\b", "Rio"),
        (r"\bCity\b", "Cidade"),
        (r"\bHighlands\b", "Terras Altas"),
        (r"\bLowlands\b", "Terras Baixas"),
        (r"\bPlains\b", "Planícies"),
        (r"\bForest\b", "Floresta"),
        (r"\bDesert\b", "Deserto"),
        (r"\bAnd\b", "e"),
        (r"\bOf\b", "de"),
        (r"\bThe\b", ""),
    ]
    for padrao, sub in substituicoes_palavras:
        t = re.sub(padrao, sub, t, flags=re.IGNORECASE)

    if any(ord(ch) > 591 for ch in t):
        t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode("ascii")

    t = re.sub(r"([aeiou])sh\b", r"\1xe", t, flags=re.IGNORECASE)
    t = re.sub(r"\bSh", "Ch", t)
    t = re.sub(r"\bsh", "ch", t)
    t = re.sub(r"kh", "c", t, flags=re.IGNORECASE)
    t = re.sub(r"([bcdfghjklmnpqrstvwxyz])oo([bcdfghjklmnpqrstvwxyz])", r"\1u\2", t, flags=re.IGNORECASE)
    t = re.sub(r"([bcdfghjklmnpqrstvwxyz])ee([bcdfghjklmnpqrstvwxyz])", r"\1i\2", t, flags=re.IGNORECASE)
    t = re.sub(r"\s{2,}", " ", t)

    return t.strip() or texto


def escolher_melhor_nome_pt(wiki_pt="", wd_pt="", osm_pt="", osm_local="", geonames_nome=""):
    for candidato_direto in (wiki_pt, wd_pt, osm_pt):
        if candidato_direto and not candidato_direto.startswith("Q"):
            limpo = limpar_prefixo_exibicao(candidato_direto)
            if limpo:
                return limpo

    for candidato_bruto in (osm_local, geonames_nome):
        if candidato_bruto:
            traduzido = transliterar_para_portugues(candidato_bruto)
            if traduzido:
                return traduzido

    return ""


def carregar_mascara_costeira_adm0():
    print("Baixando contorno costeiro global (geoBoundaries CGAZ ADM0)...", flush=True)
    req = urllib.request.Request(
        URL_GEOBOUNDARIES_ADM0,
        headers={"User-Agent": "AtlasMundialSeculoXXI/12.2"},
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        dados = json.loads(resp.read().decode("utf-8"))

    geometrias = []
    metadados = []

    for feat in dados.get("features", []):
        geom_raw = feat.get("geometry")
        if not geom_raw:
            continue
        try:
            geom = shape(geom_raw)
            if not geom.is_valid:
                geom = geom.buffer(0)
            if geom.is_empty:
                continue

            if geom.geom_type == "MultiPolygon":
                maior_poly = max(geom.geoms, key=lambda g: g.area)
                ponto_interno = maior_poly.representative_point()
            else:
                ponto_interno = geom.representative_point()

            geometrias.append(geom)
            metadados.append({
                "lat_interna": round(float(ponto_interno.y), 4),
                "lng_interna": round(float(ponto_interno.x), 4),
            })
        except Exception:
            continue

    arvore = STRtree(geometrias)
    print(f"Contorno costeiro indexado: {len(geometrias)} territórios.", flush=True)
    return geometrias, metadados, arvore


def garantir_terra_firme_costeira(lat, lng, geometrias, metadados, arvore):
    pt = Point(lng, lat)
    for idx in arvore.query(pt):
        if geometrias[idx].contains(pt):
            return round(float(lat), 4), round(float(lng), 4)

    buffer_pt = pt.buffer(0.25)
    melhor_idx = None
    menor_dist = 999.0
    for idx in arvore.query(buffer_pt):
        d = geometrias[idx].distance(pt)
        if d < menor_dist:
            menor_dist = d
            melhor_idx = int(idx)

    if melhor_idx is not None:
        geom = geometrias[melhor_idx]
        for raio in (0.02, 0.05, 0.1, 0.2):
            for dx, dy in [(raio, 0), (-raio, 0), (0, raio), (0, -raio), (raio, raio), (-raio, -raio)]:
                cand = Point(lng + dx, lat + dy)
                if geom.contains(cand):
                    return round(float(cand.y), 4), round(float(cand.x), 4)
        return metadados[melhor_idx]["lat_interna"], metadados[melhor_idx]["lng_interna"]

    return round(float(lat), 4), round(float(lng), 4)


def construir_poligono_osm_e_centro(el):
    """
    Reconstrói o polígono real da relação administrativa (Níveis 1, 2 e 3)
    a partir das ways 'outer' retornadas por `out geom;` do OpenMapTiles/OSM
    e calcula seu representative_point() garantidamente interno ao polígono.
    """
    linhas = []
    for m in el.get("members", []):
        if m.get("type") == "way" and m.get("role") in ("outer", "", None):
            geom_pts = m.get("geometry", [])
            if len(geom_pts) >= 2:
                coords = [(p["lon"], p["lat"]) for p in geom_pts if "lon" in p and "lat" in p]
                if len(coords) >= 2:
                    linhas.append(coords)

    if linhas:
        try:
            mls = MultiLineString(linhas)
            polys = list(polygonize(unary_union(mls)))
            if polys:
                poly_union = unary_union(polys)
                if not poly_union.is_valid:
                    poly_union = poly_union.buffer(0)
                if not poly_union.is_empty:
                    if poly_union.geom_type == "MultiPolygon":
                        maior = max(poly_union.geoms, key=lambda g: g.area)
                        pt_int = maior.representative_point()
                    else:
                        pt_int = poly_union.representative_point()
                    return poly_union, round(float(pt_int.y), 4), round(float(pt_int.x), 4)
        except Exception:
            pass

    bounds = el.get("bounds")
    if bounds and all(k in bounds for k in ("minlat", "maxlat", "minlon", "maxlon")):
        lat_b = round((float(bounds["minlat"]) + float(bounds["maxlat"])) / 2.0, 4)
        lng_b = round((float(bounds["minlon"]) + float(bounds["maxlon"])) / 2.0, 4)
        return None, lat_b, lng_b

    center = el.get("center", {})
    if "lat" in center and "lon" in center:
        return None, round(float(center["lat"]), 4), round(float(center["lon"]), 4)

    return None, None, None


def afastar_rotulo_da_capital(lat, lng, cap_lat, cap_lng, poly_osm):
    if cap_lat is None or cap_lng is None:
        return lat, lng
    if distancia_km(lat, lng, cap_lat, cap_lng) < 15.0:
        for dy in (0.14, -0.14, 0.08, -0.08):
            cand = Point(lng, lat + dy)
            if poly_osm is None or poly_osm.contains(cand):
                return round(lat + dy, 4), round(lng, 4)
    return lat, lng


def consultar_overpass_lote(lista_isos, regex_niveis, idx_lote, total_lotes, etapa_desc):
    """
    Baixa a geometria REAL (`out geom;`) das divisões administrativas solicitadas
    em lotes pequenos e com rotação de servidores Overpass + timeout estrito.
    """
    regex_iso = "|".join(lista_isos)
    query = f"""
    [out:json][timeout:45];
    area["ISO3166-1"~"^({regex_iso})$"]["admin_level"="2"]->.paises;
    relation(area.paises)["boundary"="administrative"]["admin_level"~"^({regex_niveis})$"]->.rels;
    .rels out geom;
    (
      node(r.rels:"admin_centre");
      node(r.rels:"capital");
    );
    out tags center;
    """
    payload = urllib.parse.urlencode({"data": query}).encode("utf-8")

    for tentativa in range(1, 4):
        endpoint = OVERPASS_ENDPOINTS[(tentativa - 1 + idx_lote) % len(OVERPASS_ENDPOINTS)]
        try:
            req = urllib.request.Request(
                endpoint,
                data=payload,
                headers={"User-Agent": "AtlasMundialSeculoXXI/12.2"},
            )
            with urllib.request.urlopen(req, timeout=55) as resp:
                texto = resp.read().decode("utf-8").strip()
                if not texto.startswith("{"):
                    raise ValueError("Resposta não-JSON do Overpass")
                dados = json.loads(texto)
            elementos = dados.get("elements", [])
            n_rels = sum(1 for e in elementos if e.get("type") == "relation")
            print(
                f"OSM [{etapa_desc}] Lote {idx_lote}/{total_lotes} ({lista_isos[0]}..{lista_isos[-1]}): {n_rels} relações com geometria.",
                flush=True,
            )
            return elementos
        except Exception as e:
            espera = 3 * tentativa
            print(
                f"Retentativa {tentativa}/3 OSM [{etapa_desc}] Lote {idx_lote}/{total_lotes} após {espera}s ({e})",
                flush=True,
            )
            time.sleep(espera)

    if len(lista_isos) > 1:
        meio = len(lista_isos) // 2
        return (
            consultar_overpass_lote(lista_isos[:meio], regex_niveis, idx_lote, total_lotes, etapa_desc)
            + consultar_overpass_lote(lista_isos[meio:], regex_niveis, idx_lote, total_lotes, etapa_desc)
        )
    print(f"AVISO: País {lista_isos} ignorado em [{etapa_desc}] após retentativas.", flush=True)
    return []


def coletar_fronteiras_osm_globais(lista_isos_globais):
    relacoes_por_id = {}
    nos_osm = {}

    # Etapa A: Nível 1 (admin_level=4) com geometria real em lotes de 12 países
    tamanho_lote_n1 = 12
    lotes_n1 = [lista_isos_globais[i : i + tamanho_lote_n1] for i in range(0, len(lista_isos_globais), tamanho_lote_n1)]
    for idx, lote in enumerate(lotes_n1, start=1):
        elems = consultar_overpass_lote(lote, "4", idx, len(lotes_n1), "Nível 1 - geom")
        for el in elems:
            tipo = el.get("type")
            eid = el.get("id")
            if tipo == "relation" and eid:
                relacoes_por_id[eid] = el
            elif tipo == "node" and eid and "lat" in el and "lon" in el:
                nos_osm[eid] = el
        time.sleep(1.2)

    # Etapa B: Níveis 2 e 3 (admin_level=5, 6, 7) com geometria real em lotes menores (6 países)
    tamanho_lote_n23 = 6
    lotes_n23 = [lista_isos_globais[i : i + tamanho_lote_n23] for i in range(0, len(lista_isos_globais), tamanho_lote_n23)]
    for idx, lote in enumerate(lotes_n23, start=1):
        elems = consultar_overpass_lote(lote, "5|6|7", idx, len(lotes_n23), "Níveis 2-3 - geom")
        for el in elems:
            tipo = el.get("type")
            eid = el.get("id")
            if tipo == "relation" and eid:
                relacoes_por_id[eid] = el
            elif tipo == "node" and eid and "lat" in el and "lon" in el:
                nos_osm[eid] = el
        time.sleep(1.2)

    print(f"Total único de fronteiras regionais OSM com geometria real: {len(relacoes_por_id)} relações.", flush=True)
    return relacoes_por_id, nos_osm


def enriquecer_lote_wikidata_pt(qids):
    wd_info = {}
    lista_qids = sorted(set(qids))
    tamanho_lote = 200
    print(f"Enriquecendo {len(lista_qids)} QIDs no Wikidata/Wikipédia PT...", flush=True)
    for i in range(0, len(lista_qids), tamanho_lote):
        lote = lista_qids[i : i + tamanho_lote]
        valores_q = " ".join(f"wd:{q}" for q in lote)
        query = f"""
        SELECT DISTINCT ?item ?itemLabel ?wikiPtTitle ?iso ?capLabel ?capWikiPt ?capCoord WHERE {{
          VALUES ?item {{ {valores_q} }}
          OPTIONAL {{
            ?item wdt:P17 ?country .
            ?country wdt:P297 ?iso .
          }}
          OPTIONAL {{
            ?item wdt:P36 ?cap .
            ?cap wdt:P625 ?capCoord .
            OPTIONAL {{
              ?capSitelink schema:about ?cap ;
                           schema:isPartOf <https://pt.wikipedia.org/> ;
                           schema:name ?capWikiPt .
            }}
          }}
          OPTIONAL {{
            ?sitelink schema:about ?item ;
                      schema:isPartOf <https://pt.wikipedia.org/> ;
                      schema:name ?wikiPtTitle .
          }}
          SERVICE wikibase:label {{ bd:serviceParam wikibase:language "pt,pt-br,en,fr,es". }}
        }}
        """
        url = URL_WIKIDATA_SPARQL + "?format=json&query=" + urllib.parse.quote(query)
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "AtlasMundialSeculoXXI/12.2 (https://github.com/adminjoaoperes/meunavegadoratlas)",
                "Accept": "application/sparql-results+json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=50) as resp:
                dados = json.loads(resp.read().decode("utf-8"))
            for b in dados.get("results", {}).get("bindings", []):
                item_uri = b.get("item", {}).get("value", "")
                qid = item_uri.rsplit("/", 1)[-1] if item_uri else ""
                lbl = b.get("itemLabel", {}).get("value", "")
                wiki_pt = b.get("wikiPtTitle", {}).get("value", "")
                if wiki_pt:
                    wiki_pt = re.sub(r"\s*\([^)]*\)", "", wiki_pt).strip()
                iso = b.get("iso", {}).get("value", "").upper()
                cap_lbl = b.get("capLabel", {}).get("value", "")
                cap_wiki_pt = b.get("capWikiPt", {}).get("value", "")
                if cap_wiki_pt:
                    cap_wiki_pt = re.sub(r"\s*\([^)]*\)", "", cap_wiki_pt).strip()
                cap_coord = b.get("capCoord", {}).get("value", "")

                cap_lat, cap_lng = None, None
                m = re.match(r"Point\(([-\d.]+)\s+([-\d.]+)\)", cap_coord)
                if m and (cap_wiki_pt or (cap_lbl and not cap_lbl.startswith("Q"))):
                    cap_lng = round(float(m.group(1)), 4)
                    cap_lat = round(float(m.group(2)), 4)

                if qid:
                    atual = wd_info.setdefault(qid, {"wiki_pt": "", "wd_pt": "", "iso": "", "capitais": []})
                    if wiki_pt and not atual["wiki_pt"]:
                        atual["wiki_pt"] = wiki_pt
                    if lbl and not lbl.startswith("Q") and not atual["wd_pt"]:
                        atual["wd_pt"] = lbl
                    if iso and not atual["iso"]:
                        atual["iso"] = iso
                    if cap_lat is not None:
                        melhor_cap = cap_wiki_pt or cap_lbl
                        if not any(normalizar_nome(c["nome"]) == normalizar_nome(melhor_cap) for c in atual["capitais"]):
                            atual["capitais"].append({"nome": melhor_cap, "lat": cap_lat, "lng": cap_lng})
        except Exception as e:
            print(f"Aviso Wikidata lote {i // tamanho_lote + 1}: {e}", flush=True)
        time.sleep(0.25)
    return wd_info


def baixar_paises_e_capitais_nacionais_wikidata():
    print("Consultando países e capitais nacionais no Wikidata...", flush=True)
    nomes_pt = {}
    capitais_nacionais = []
    query = """
    SELECT DISTINCT ?iso ?countryLabel ?wikiPtTitle ?capLabel ?capWikiPt ?capCoord WHERE {
      ?country wdt:P297 ?iso .
      FILTER NOT EXISTS { ?country wdt:P31 wd:Q3024240 }
      OPTIONAL {
        ?sitelink schema:about ?country ;
                  schema:isPartOf <https://pt.wikipedia.org/> ;
                  schema:name ?wikiPtTitle .
      }
      OPTIONAL {
        ?country wdt:P36 ?cap .
        ?cap wdt:P625 ?capCoord .
        OPTIONAL {
          ?capSitelink schema:about ?cap ;
                       schema:isPartOf <https://pt.wikipedia.org/> ;
                       schema:name ?capWikiPt .
        }
      }
      SERVICE wikibase:label { bd:serviceParam wikibase:language "pt,pt-br,en,es,fr". }
    }
    """
    url = URL_WIKIDATA_SPARQL + "?format=json&query=" + urllib.parse.quote(query)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "AtlasMundialSeculoXXI/12.2 (https://github.com/adminjoaoperes/meunavegadoratlas)",
            "Accept": "application/sparql-results+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            dados = json.loads(resp.read().decode("utf-8"))
        for b in dados.get("results", {}).get("bindings", []):
            iso = b.get("iso", {}).get("value", "").upper()
            lbl = b.get("countryLabel", {}).get("value", "")
            wiki_pt = b.get("wikiPtTitle", {}).get("value", "")
            if wiki_pt:
                wiki_pt = re.sub(r"\s*\([^)]*\)", "", wiki_pt).strip()
            escolhido = escolher_melhor_nome_pt(wiki_pt=wiki_pt, wd_pt=lbl)
            if iso and escolhido and iso not in nomes_pt:
                nomes_pt[iso] = escolhido

            cap_lbl = b.get("capLabel", {}).get("value", "")
            cap_wiki_pt = b.get("capWikiPt", {}).get("value", "")
            if cap_wiki_pt:
                cap_wiki_pt = re.sub(r"\s*\([^)]*\)", "", cap_wiki_pt).strip()
            cap_coord = b.get("capCoord", {}).get("value", "")
            m = re.match(r"Point\(([-\d.]+)\s+([-\d.]+)\)", cap_coord)
            melhor_cap = cap_wiki_pt or (cap_lbl if (cap_lbl and not cap_lbl.startswith("Q")) else "")
            if iso and melhor_cap and m:
                capitais_nacionais.append({
                    "iso": iso,
                    "nome": melhor_cap,
                    "lng": round(float(m.group(1)), 4),
                    "lat": round(float(m.group(2)), 4),
                })
    except Exception as e:
        print(f"Aviso países/capitais Wikidata: {e}", flush=True)
    return nomes_pt, capitais_nacionais


def eh_divisao_municipal_osm(tags):
    place = (tags.get("place") or "").lower()
    if place in ("municipality", "city", "town", "village", "suburb", "borough", "hamlet", "locality"):
        return True
    border_type = (tags.get("border_type") or "").lower()
    if any(k in border_type for k in ("municip", "commune", "city", "town", "village", "parish", "ward", "barrio")):
        return True
    prefixo_local = (tags.get("name:prefix") or tags.get("admin_type:FR") or tags.get("admin_type:ES") or "").lower()
    if any(k in prefixo_local for k in ("commune", "municipio", "município", "municipality", "gemeinde", "comune")):
        return True
    return False


def deduzir_mapa_niveis_por_pais(rels_por_pais_e_level, contagem_gn_por_pais):
    mapa_niveis = {}
    for pais_iso, niveis_dict in rels_por_pais_e_level.items():
        niveis_presentes = sorted(k for k, v in niveis_dict.items() if len(v) > 0)
        if not niveis_presentes:
            continue

        niveis_regionais = []
        for lvl in niveis_presentes:
            regs = niveis_dict[lvl]
            qtd = len(regs)
            qtd_com_capital = sum(1 for r in regs if len(r.get("capitais", [])) > 0)
            taxa_capital = qtd_com_capital / qtd if qtd > 0 else 0.0

            if not niveis_regionais:
                niveis_regionais.append(lvl)
            else:
                qtd_pai = len(niveis_dict[niveis_regionais[-1]])
                gn_c = contagem_gn_por_pais.get(pais_iso, {})

                if len(niveis_regionais) == 1:
                    tem_ppla2 = gn_c.get("PPLA2", 0) >= max(5, int(qtd * 0.45))
                    if qtd <= max(qtd_pai * 12, 120) and (taxa_capital >= 0.55 or tem_ppla2):
                        niveis_regionais.append(lvl)
                    elif pais_iso == "US" and lvl == 6:
                        niveis_regionais.append(lvl)
                    else:
                        break
                elif len(niveis_regionais) == 2:
                    tem_ppla3 = gn_c.get("PPLA3", 0) >= max(5, int(qtd * 0.35))
                    if qtd <= max(qtd_pai * 6, 450) and (taxa_capital >= 0.55 or tem_ppla3):
                        niveis_regionais.append(lvl)
                    break
                else:
                    break

        mapa_niveis[pais_iso] = {
            lvl_osm: idx + 1
            for idx, lvl_osm in enumerate(niveis_regionais[:3])
        }
    return mapa_niveis


def validar_capital_no_poligono(cap_lat, cap_lng, poly_osm, lat_reg, lng_reg):
    """
    Garante que a capital regional esteja fisicamente dentro do polígono real
    da sua região (ou dentro de margem mínima de 12 km em ilhas/rios limítrofes).
    """
    if poly_osm is not None:
        pt_cap = Point(cap_lng, cap_lat)
        if poly_osm.buffer(0.08).contains(pt_cap):
            return cap_lat, cap_lng
        return lat_reg, lng_reg
    return cap_lat, cap_lng


def gerar_geojson():
    geometrias_costa, metadados_costa, arvore_costa = carregar_mascara_costeira_adm0()
    nomes_paises_pt, capitais_nacionais_wd = baixar_paises_e_capitais_nacionais_wikidata()

    print("Baixando base complementar do GeoNames (allCountries)...", flush=True)
    req = urllib.request.Request(
        URL_GEONAMES, headers={"User-Agent": "AtlasMundialSeculoXXI/12.2"}
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        dados_zip = resp.read()

    contagem_admin_gn = defaultdict(lambda: defaultdict(int))
    pop_pais = defaultdict(int)
    paises_gn = []
    sedes_nacionais_gn = []
    sedes_gn_por_pais_nome = defaultdict(list)
    sedes_gn_por_pais_fcode = defaultdict(list)
    sedes_gn_por_codigo = defaultdict(list)
    gn_admin_por_pais_nivel = defaultdict(lambda: defaultdict(list))

    with zipfile.ZipFile(io.BytesIO(dados_zip)) as zf:
        with zf.open("allCountries.txt") as f:
            for linha_bytes in f:
                colunas = linha_bytes.decode("utf-8").rstrip("\r\n").split("\t")
                if len(colunas) < 15:
                    continue

                fclass = colunas[6]
                fcode = colunas[7]
                pais_iso = colunas[8]
                if not pais_iso:
                    continue

                if fclass == "P" and fcode in ("PPLC", "PPLA", "PPLA2", "PPLA3", "PPLA4"):
                    contagem_admin_gn[pais_iso][fcode] += 1
                    lat_s = round(float(colunas[4]), 4)
                    lng_s = round(float(colunas[5]), 4)
                    pop_s = int(colunas[14] or 0)
                    adm1_c, adm2_c, adm3_c = colunas[10], colunas[11], colunas[12]

                    sede_obj = {
                        "id": colunas[0],
                        "nome": colunas[1],
                        "nome_ascii": colunas[2],
                        "lat": lat_s,
                        "lng": lng_s,
                        "fcode": fcode,
                        "adm1": adm1_c,
                        "adm2": adm2_c,
                        "adm3": adm3_c,
                        "pop": pop_s,
                    }
                    if fcode == "PPLC":
                        sedes_nacionais_gn.append(sede_obj | {"pais": pais_iso})
                    sedes_gn_por_pais_fcode[(pais_iso, fcode)].append(sede_obj)
                    for nm_cand in (colunas[1], colunas[2]):
                        n_c = normalizar_nome(nm_cand)
                        if n_c:
                            sedes_gn_por_pais_nome[(pais_iso, n_c)].append(sede_obj)

                    if fcode in ("PPLC", "PPLA") and adm1_c:
                        sedes_gn_por_codigo[(pais_iso, 1, adm1_c)].append(sede_obj)
                    elif fcode == "PPLA2" and adm1_c and adm2_c:
                        sedes_gn_por_codigo[(pais_iso, 2, f"{adm1_c}.{adm2_c}")].append(sede_obj)
                    elif fcode == "PPLA3" and adm1_c and adm2_c and adm3_c:
                        sedes_gn_por_codigo[(pais_iso, 3, f"{adm1_c}.{adm2_c}.{adm3_c}")].append(sede_obj)
                    continue

                if fclass != "A":
                    continue

                if fcode in ("PCLI", "PCLIX", "PCLS", "PCLD", "TERR", "ADM1", "ADM2", "ADM3", "ADM4"):
                    contagem_admin_gn[pais_iso][fcode] += 1

                if fcode in ("PCLI", "PCLIX", "PCLS", "PCLD", "TERR"):
                    pop_pais[pais_iso] = max(pop_pais[pais_iso], int(colunas[14] or 0))
                    paises_gn.append((
                        colunas[0], colunas[1], colunas[2],
                        round(float(colunas[4]), 4), round(float(colunas[5]), 4),
                        fcode, pais_iso, int(colunas[14] or 0),
                    ))
                elif fcode in ("ADM1", "ADM2", "ADM3"):
                    lvl_num = int(fcode[-1])
                    gn_admin_por_pais_nivel[pais_iso][lvl_num].append({
                        "id": colunas[0],
                        "nome": colunas[1],
                        "nome_ascii": colunas[2],
                        "lat": round(float(colunas[4]), 4),
                        "lng": round(float(colunas[5]), 4),
                        "adm1": colunas[10],
                        "adm2": colunas[11],
                        "adm3": colunas[12],
                        "pop": int(colunas[14] or 0),
                    })

    print("GeoNames processado. Iniciando coleta geométrica (out geom) no OSM...", flush=True)
    isos_soberanos = sorted({
        p[6] for p in paises_gn
        if not ((contagem_admin_gn[p[6]]["PCLS"] + contagem_admin_gn[p[6]]["PCLD"] + contagem_admin_gn[p[6]]["TERR"]) > 0
                and (contagem_admin_gn[p[6]]["PCLI"] + contagem_admin_gn[p[6]]["PCLIX"]) == 0)
    })
    relacoes_osm, nos_osm = coletar_fronteiras_osm_globais(isos_soberanos)

    qids_osm = set()
    for el in relacoes_osm.values():
        wd = el.get("tags", {}).get("wikidata", "").strip()
        if re.match(r"^Q\d+$", wd):
            qids_osm.add(wd)
    wd_info = enriquecer_lote_wikidata_pt(qids_osm)

    rels_por_pais_e_level = defaultdict(lambda: defaultdict(list))
    for osm_id, el in relacoes_osm.items():
        tags = el.get("tags", {})
        if tags.get("maritime") == "yes" or tags.get("boundary") != "administrative":
            continue
        if eh_divisao_municipal_osm(tags):
            continue

        try:
            adm_lvl = int(tags.get("admin_level", "0"))
        except ValueError:
            continue
        if adm_lvl not in (4, 5, 6, 7):
            continue

        wd_qid = tags.get("wikidata", "").strip()
        info_wd = wd_info.get(wd_qid, {})
        iso_3166_2 = tags.get("ISO3166-2", "").strip().upper()
        iso = (
            tags.get("ISO3166-1:alpha2")
            or iso_3166_2[:2]
            or info_wd.get("iso", "")
        ).upper()
        if not re.match(r"^[A-Z]{2}$", iso):
            continue

        nome_pt = escolher_melhor_nome_pt(
            wiki_pt=info_wd.get("wiki_pt", ""),
            wd_pt=info_wd.get("wd_pt", ""),
            osm_pt=tags.get("name:pt", ""),
            osm_local=tags.get("name") or tags.get("int_name") or "",
        )
        if not nome_pt:
            continue

        poly_osm, lat_r, lng_r = construir_poligono_osm_e_centro(el)
        if lat_r is None or lng_r is None:
            continue

        caps_osm = []
        for m in el.get("members", []):
            if m.get("type") != "node":
                continue
            role = m.get("role")
            no = nos_osm.get(m.get("ref"))
            if not no:
                continue
            if role in ("admin_centre", "capital"):
                ntags = no.get("tags", {})
                c_nome = escolher_melhor_nome_pt(
                    osm_pt=ntags.get("name:pt", ""),
                    osm_local=ntags.get("name") or ntags.get("int_name") or "",
                )
                if c_nome and not any(normalizar_nome(c["nome"]) == normalizar_nome(c_nome) for c in caps_osm):
                    caps_osm.append({
                        "nome": c_nome,
                        "lat": round(float(no["lat"]), 4),
                        "lng": round(float(no["lon"]), 4),
                        "fonte": "OSM",
                    })

        if not caps_osm:
            for c_wd in info_wd.get("capitais", []):
                caps_osm.append({
                    "nome": c_wd["nome"],
                    "lat": c_wd["lat"],
                    "lng": c_wd["lng"],
                    "fonte": "WIKIDATA",
                })

        if not caps_osm:
            nm_reg_norm = normalizar_nome(nome_pt)
            nm_loc_norm = normalizar_nome(tags.get("name", ""))
            for n_busca in (nm_reg_norm, nm_loc_norm):
                if n_busca and (iso, n_busca) in sedes_gn_por_pais_nome:
                    for s_gn in sorted(sedes_gn_por_pais_nome[(iso, n_busca)], key=lambda x: -x["pop"]):
                        if s_gn["fcode"] in ("PPLA", "PPLA2", "PPLA3", "PPLC"):
                            caps_osm.append({
                                "nome": transliterar_para_portugues(s_gn["nome"]),
                                "lat": s_gn["lat"],
                                "lng": s_gn["lng"],
                                "fonte": "GEONAMES",
                            })
                            break
                if caps_osm:
                    break

        if not caps_osm and poly_osm is not None:
            for fc_b in ("PPLC", "PPLA", "PPLA2", "PPLA3"):
                sedes_dentro = [
                    s for s in sedes_gn_por_pais_fcode.get((iso, fc_b), [])
                    if poly_osm.contains(Point(s["lng"], s["lat"]))
                ]
                if sedes_dentro:
                    s_top = sorted(sedes_dentro, key=lambda x: -x["pop"])[0]
                    caps_osm.append({
                        "nome": transliterar_para_portugues(s_top["nome"]),
                        "lat": s_top["lat"],
                        "lng": s_top["lng"],
                        "fonte": "GEONAMES_POLY",
                    })
                    break

        rels_por_pais_e_level[iso][adm_lvl].append({
            "osm_id": osm_id,
            "iso": iso,
            "admin_level_osm": adm_lvl,
            "iso_3166_2": iso_3166_2,
            "nome": nome_pt,
            "nome_local": limpar_prefixo_exibicao(tags.get("name", "") or nome_pt),
            "lat": lat_r,
            "lng": lng_r,
            "poly_osm": poly_osm,
            "wikidata": wd_qid,
            "capitais": caps_osm,
        })

    mapa_niveis_osm = deduzir_mapa_niveis_por_pais(rels_por_pais_e_level, contagem_admin_gn)

    features = []
    vistas_pais = set()
    capitais_para_exportar = []

    # 0. Nível 0 (Países) e Nível 4 (Territórios Especiais)
    for gid, nome, nome_ascii, lat, lng, fcode, pais_iso, pop in paises_gn:
        if pais_iso in vistas_pais:
            continue
        c = contagem_admin_gn[pais_iso]
        eh_territorio_especial = (c["PCLS"] + c["PCLD"] + c["TERR"]) > 0 and (c["PCLI"] + c["PCLIX"]) == 0
        nivel = 4 if eh_territorio_especial else 0
        nome_exibicao = nomes_paises_pt.get(pais_iso) or transliterar_para_portugues(nome)
        lat_t, lng_t = garantir_terra_firme_costeira(lat, lng, geometrias_costa, metadados_costa, arvore_costa)

        vistas_pais.add(pais_iso)
        features.append({
            "type": "Feature",
            "properties": {
                "id": gid,
                "nome": nome_exibicao.upper(),
                "pais": pais_iso,
                "nivel": nivel,
                "pop": max(pop, pop_pais[pais_iso]),
            },
            "geometry": {"type": "Point", "coordinates": [lng_t, lat_t]},
        })

    # 1 -> 2 -> 3: Cascata Rígida com Validação Espacial Real por Polígono
    for pais_iso in sorted(vistas_pais):
        c_gn = contagem_admin_gn[pais_iso]
        eh_territorio_especial = (c_gn["PCLS"] + c_gn["PCLD"] + c_gn["TERR"]) > 0 and (c_gn["PCLI"] + c_gn["PCLIX"]) == 0
        if eh_territorio_especial:
            continue

        niveis_osm_pais = mapa_niveis_osm.get(pais_iso, {})
        osm_por_nivel_atlas = {v: k for k, v in niveis_osm_pais.items()}

        pais_validados_n1 = []
        pais_validados_n2 = []

        for nivel_atlas in (1, 2, 3):
            if nivel_atlas == 2 and not pais_validados_n1:
                break
            if nivel_atlas == 3 and not pais_validados_n2:
                break

            adm_lvl_osm = osm_por_nivel_atlas.get(nivel_atlas)
            candidatos_nivel = []

            if adm_lvl_osm is not None:
                candidatos_nivel = list(rels_por_pais_e_level[pais_iso][adm_lvl_osm])

            if not candidatos_nivel:
                if nivel_atlas == 1 and gn_admin_por_pais_nivel[pais_iso][1]:
                    for g_item in gn_admin_por_pais_nivel[pais_iso][1]:
                        sedes_cod = sedes_gn_por_codigo.get((pais_iso, 1, g_item["adm1"]), [])
                        caps_g = [
                            {"nome": transliterar_para_portugues(s["nome"]), "lat": s["lat"], "lng": s["lng"], "fonte": "GEONAMES"}
                            for s in sorted(sedes_cod, key=lambda x: -x["pop"])[:1]
                        ]
                        candidatos_nivel.append({
                            "osm_id": f"gn_{g_item['id']}",
                            "iso": pais_iso,
                            "iso_3166_2": "",
                            "nome": transliterar_para_portugues(g_item["nome_ascii"] or g_item["nome"]),
                            "nome_local": g_item["nome"],
                            "lat": g_item["lat"],
                            "lng": g_item["lng"],
                            "poly_osm": None,
                            "wikidata": "",
                            "capitais": caps_g,
                        })
                else:
                    break

            vistos_no_nivel = set()
            for reg in sorted(candidatos_nivel, key=lambda r: (0 if r.get("iso_3166_2") else 1, -len(r.get("capitais", [])), str(r["osm_id"]))):
                nm_norm = normalizar_nome(reg["nome"])
                if not nm_norm or nm_norm in vistos_no_nivel:
                    continue

                poly_osm = reg.get("poly_osm")
                lat_t, lng_t = garantir_terra_firme_costeira(reg["lat"], reg["lng"], geometrias_costa, metadados_costa, arvore_costa)

                # Trava espacial hierárquica: Nível 2 dentro de Nível 1; Nível 3 dentro de Nível 2
                if nivel_atlas == 2:
                    pt_atual = Point(lng_t, lat_t)
                    polys_n1 = [p[2] for p in pais_validados_n1 if p[2] is not None]
                    if polys_n1:
                        pertence_a_pai_n1 = any(p1_poly.buffer(0.03).contains(pt_atual) for p1_poly in polys_n1)
                    else:
                        pertence_a_pai_n1 = len(pais_validados_n1) > 0
                    if not pertence_a_pai_n1:
                        continue
                elif nivel_atlas == 3:
                    pt_atual = Point(lng_t, lat_t)
                    polys_n2 = [p[2] for p in pais_validados_n2 if p[2] is not None]
                    if polys_n2:
                        pertence_a_pai_n2 = any(p2_poly.buffer(0.02).contains(pt_atual) for p2_poly in polys_n2)
                    else:
                        pertence_a_pai_n2 = len(pais_validados_n2) > 0
                    if not pertence_a_pai_n2:
                        continue

                # Valida cada capital dentro do polígono real da própria divisão administrativa
                caps_validadas = []
                for cap in reg.get("capitais", []):
                    c_lat, c_lng = garantir_terra_firme_costeira(cap["lat"], cap["lng"], geometrias_costa, metadados_costa, arvore_costa)
                    c_lat, c_lng = validar_capital_no_poligono(c_lat, c_lng, poly_osm, lat_t, lng_t)
                    caps_validadas.append({
                        "nome": cap["nome"],
                        "lat": c_lat,
                        "lng": c_lng,
                    })

                cap_principal = caps_validadas[0] if caps_validadas else None
                lat_rotulo, lng_rotulo = afastar_rotulo_da_capital(
                    lat_t,
                    lng_t,
                    cap_principal["lat"] if cap_principal else None,
                    cap_principal["lng"] if cap_principal else None,
                    poly_osm,
                )

                vistos_no_nivel.add(nm_norm)
                if nivel_atlas == 1:
                    pais_validados_n1.append((lat_rotulo, lng_rotulo, poly_osm, reg.get("iso_3166_2", "")))
                elif nivel_atlas == 2:
                    pais_validados_n2.append((lat_rotulo, lng_rotulo, poly_osm, reg.get("iso_3166_2", "")))

                features.append({
                    "type": "Feature",
                    "properties": {
                        "id": f"r{nivel_atlas}_{reg['osm_id']}",
                        "nome": reg["nome"].upper(),
                        "pais": pais_iso,
                        "nivel": nivel_atlas,
                        "pop": 100000 // nivel_atlas,
                    },
                    "geometry": {"type": "Point", "coordinates": [lng_rotulo, lat_rotulo]},
                })

                for idx_c, cap_v in enumerate(caps_validadas):
                    capitais_para_exportar.append({
                        "id": f"c{nivel_atlas}_{reg['osm_id']}_{idx_c}",
                        "nome": cap_v["nome"],
                        "pais": pais_iso,
                        "nivel": nivel_atlas,
                        "capital": nivel_atlas + 1,
                        "lat": cap_v["lat"],
                        "lng": cap_v["lng"],
                    })

    with open(ARQUIVO_CACHE_CASCATA, "w", encoding="utf-8") as f_cache:
        json.dump(
            {
                "paises_validos": sorted(vistas_pais),
                "capitais_nacionais_wd": capitais_nacionais_wd,
                "capitais_nacionais_gn": sedes_nacionais_gn,
                "capitais_regionais": capitais_para_exportar,
            },
            f_cache,
            ensure_ascii=False,
        )

    features.sort(key=lambda x: (x["properties"]["nivel"], -x["properties"]["pop"]))
    for feat in features:
        del feat["properties"]["pop"]

    geojson = {"type": "FeatureCollection", "features": features}
    with open(ARQUIVO_SAIDA, "w", encoding="utf-8") as out:
        json.dump(geojson, out, ensure_ascii=False, separators=(",", ":"))

    print(
        f"Concluído v12.2: {len(features)} rótulos salvos em {ARQUIVO_SAIDA} | "
        f"{len(capitais_para_exportar)} capitais regionais validadas por polígono em cascata.",
        flush=True,
    )


if __name__ == "__main__":
    gerar_geojson()