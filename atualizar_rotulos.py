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

from shapely.geometry import Point, shape
from shapely.strtree import STRtree

URL_GEONAMES = "https://download.geonames.org/export/dump/allCountries.zip"
URL_WIKIDATA_SPARQL = "https://query.wikidata.org/sparql"
URL_GEOBOUNDARIES_ADM1 = "https://github.com/wmgeolab/geoBoundaries/raw/main/releaseData/CGAZ/geoBoundariesCGAZ_ADM1.geojson"
OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]
ARQUIVO_SAIDA = "rotulos_admin.geojson"
ARQUIVO_CACHE_CASCATA = "_cascata_fronteiras.json"

# Níveis administrativos do OpenMapTiles/OSM passíveis de serem regionais (excluindo níveis puramente municipais >= 8)
NIVEIS_OSM_CANDIDATOS = (3, 4, 5, 6, 7)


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


def carregar_mascara_terrestre():
    """Carrega a malha terrestre global (geoBoundaries CGAZ ADM1) para garantir terra firme e identificação espacial."""
    print("Baixando malha terrestre global (geoBoundaries CGAZ)...")
    req = urllib.request.Request(
        URL_GEOBOUNDARIES_ADM1,
        headers={"User-Agent": "AtlasMundialSeculoXXI/10.0"},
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

            centroide = geom.centroid
            if geom.contains(centroide):
                ponto_interno = centroide
            else:
                if geom.geom_type == "MultiPolygon":
                    maior_poly = max(geom.geoms, key=lambda g: g.area)
                    ponto_interno = maior_poly.representative_point()
                else:
                    ponto_interno = geom.representative_point()

            props = feat.get("properties", {})
            nome_poly = props.get("shapeName") or props.get("ADM1_NAME") or ""
            iso3 = (props.get("shapeGroup") or "").upper()

            geometrias.append(geom)
            metadados.append({
                "idx": len(geometrias) - 1,
                "nome": limpar_prefixo_exibicao(nome_poly),
                "iso3": iso3,
                "lat_interna": round(float(ponto_interno.y), 4),
                "lng_interna": round(float(ponto_interno.x), 4),
            })
        except Exception:
            continue

    arvore = STRtree(geometrias)
    print(f"Malha terrestre indexada: {len(geometrias)} polígonos.")
    return geometrias, metadados, arvore


def localizar_poligono_terrestre(lat, lng, geometrias, arvore):
    pt = Point(lng, lat)
    for idx in arvore.query(pt):
        if geometrias[idx].contains(pt):
            return int(idx)
    buffer_pt = pt.buffer(0.02)
    melhor_idx = None
    menor_dist = 999.0
    for idx in arvore.query(buffer_pt):
        d = geometrias[idx].distance(pt)
        if d < menor_dist:
            menor_dist = d
            melhor_idx = int(idx)
    return melhor_idx


def garantir_terra_firme(lat, lng, geometrias, metadados, arvore, poly_idx_forcado=None):
    """Confina o ponto rigorosamente em terra firme (nunca no mar, lago ou rio)."""
    pt = Point(lng, lat)
    idx = poly_idx_forcado if poly_idx_forcado is not None else localizar_poligono_terrestre(lat, lng, geometrias, arvore)
    if idx is not None:
        geom = geometrias[idx]
        if not geom.contains(pt):
            if geom.distance(pt) < 0.25:
                for dx, dy in [(0.02, 0), (-0.02, 0), (0, 0.02), (0, -0.02), (0.05, 0.05), (-0.05, -0.05)]:
                    cand = Point(lng + dx, lat + dy)
                    if geom.contains(cand):
                        return round(float(cand.y), 4), round(float(cand.x), 4), idx
            return metadados[idx]["lat_interna"], metadados[idx]["lng_interna"], idx
    return round(float(lat), 4), round(float(lng), 4), idx


def afastar_rotulo_da_capital(lat, lng, cap_lat, cap_lng, poly_idx, geometrias):
    """Evita que o texto do rótulo fique colado exatamente em cima do marcador da sua capital, mantendo-o em terra firme."""
    if cap_lat is None or cap_lng is None:
        return lat, lng
    if distancia_km(lat, lng, cap_lat, cap_lng) < 12.0 and poly_idx is not None:
        geom = geometrias[poly_idx]
        for dy in (0.12, -0.12, 0.06, -0.06):
            cand = Point(lng, lat + dy)
            if geom.contains(cand):
                return round(lat + dy, 4), round(lng, 4)
    return lat, lng


def consultar_overpass_bloco(bbox_str, nome_bloco):
    """Coleta todas as fronteiras administrativas regionais (admin_level 3 a 7) do OpenMapTiles/OSM."""
    query = f"""
    [out:json][timeout:75][bbox:{bbox_str}];
    relation["boundary"="administrative"]["admin_level"~"^[3-7]$"]->.rels;
    .rels out body center;
    node(r.rels:"admin_centre");
    out tags center;
    node(r.rels:"capital");
    out tags center;
    node(r.rels:"label");
    out tags center;
    """
    payload = urllib.parse.urlencode({"data": query}).encode("utf-8")

    for tentativa in range(1, 5):
        endpoint = OVERPASS_ENDPOINTS[(tentativa - 1) % len(OVERPASS_ENDPOINTS)]
        try:
            req = urllib.request.Request(
                endpoint,
                data=payload,
                headers={"User-Agent": "AtlasMundialSeculoXXI/10.0"},
            )
            with urllib.request.urlopen(req, timeout=90) as resp:
                texto = resp.read().decode("utf-8").strip()
                if not texto.startswith("{"):
                    raise ValueError("Resposta vazia/não-JSON do Overpass")
                dados = json.loads(texto)
            elementos = dados.get("elements", [])
            n_rels = sum(1 for e in elementos if e.get("type") == "relation")
            print(f"OpenMapTiles/OSM [{nome_bloco}]: {n_rels} fronteiras regionais (admin_level 3-7).")
            return elementos
        except Exception as e:
            espera = 5 * tentativa
            print(f"Retentativa {tentativa}/4 Overpass [{nome_bloco}] após {espera}s ({e})")
            time.sleep(espera)

    print(f"AVISO: Bloco [{nome_bloco}] não respondeu; será complementado pelas fontes secundárias.")
    return []


def coletar_fronteiras_openmaptiles_osm():
    blocos = [
        ("0,-20,38,55", "África Norte & Oriente Médio"),
        ("-36,-20,0,55", "África Sul & Central"),
        ("35,-25,52,65", "Europa Sul & Leste"),
        ("52,-25,72,65", "Europa Norte"),
        ("-10,55,40,105", "Ásia Sul & Central"),
        ("40,55,78,180", "Ásia Norte & Sibéria"),
        ("-10,105,45,180", "Ásia Leste & Sudeste"),
        ("-50,110,-5,180", "Oceania"),
        ("38,-170,75,-50", "América do Norte (Norte)"),
        ("5,-130,38,-50", "América do Norte (Sul) & Central"),
        ("-20,-85,15,-32", "América do Sul (Norte)"),
        ("-58,-85,-20,-32", "América do Sul (Sul)"),
    ]

    relacoes_por_id = {}
    nos_osm = {}

    for bbox, titulo in blocos:
        elems = consultar_overpass_bloco(bbox, titulo)
        for el in elems:
            tipo = el.get("type")
            eid = el.get("id")
            if tipo == "relation" and eid:
                relacoes_por_id[eid] = el
            elif tipo == "node" and eid and "lat" in el and "lon" in el:
                nos_osm[eid] = el
        time.sleep(3.5)

    print(f"Total único de fronteiras regionais OSM: {len(relacoes_por_id)} relações.")
    return relacoes_por_id, nos_osm


def enriquecer_lote_wikidata_pt(qids):
    """Consulta Wikidata e Wikipédia PT em lote para obter traduções oficiais e capitais (P36)."""
    wd_info = {}
    lista_qids = sorted(set(qids))
    tamanho_lote = 180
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
                "User-Agent": "AtlasMundialSeculoXXI/10.0 (https://github.com/adminjoaoperes/meunavegadoratlas)",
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
            print(f"Aviso Wikidata lote {i // tamanho_lote + 1}: {e}")
        time.sleep(0.3)
    return wd_info


def baixar_nomes_paises_pt():
    nomes_pt = {}
    query = """
    SELECT DISTINCT ?iso ?countryLabel ?wikiPtTitle WHERE {
      ?country wdt:P297 ?iso .
      OPTIONAL {
        ?sitelink schema:about ?country ;
                  schema:isPartOf <https://pt.wikipedia.org/> ;
                  schema:name ?wikiPtTitle .
      }
      SERVICE wikibase:label { bd:serviceParam wikibase:language "pt,pt-br,en". }
    }
    """
    url = URL_WIKIDATA_SPARQL + "?format=json&query=" + urllib.parse.quote(query)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "AtlasMundialSeculoXXI/10.0 (https://github.com/adminjoaoperes/meunavegadoratlas)",
            "Accept": "application/sparql-results+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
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
    except Exception as e:
        print(f"Aviso nomes países Wikidata: {e}")
    return nomes_pt


def eh_divisao_municipal_osm(tags):
    """Detecta se uma relação OSM representa nível municipal/local (excluído pela regra do Atlas)."""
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
    """
    Identifica por país quais admin_levels do OpenMapTiles/OSM correspondem aos níveis regionais 1, 2 e 3,
    ignorando o nível terminal municipal (ex.: Congo só tem Nível 1; Malawi tem Nível 1 e 2; França tem Nível 1, 2 e 3).
    """
    mapa_niveis = {}
    for pais_iso, niveis_dict in rels_por_pais_e_level.items():
        # Ordena os admin_levels presentes no país (ex.: [4, 6] no Malawi; [4, 6, 7] na França; [4, 6] no Congo onde 6 é municipal)
        niveis_presentes = sorted(k for k, v in niveis_dict.items() if len(v) > 0)
        if not niveis_presentes:
            continue

        # Remove o último nível se ele for um salto explosivo de granularidade municipal (> 6x o nível anterior ou > 600 unidades locais)
        niveis_regionais = []
        for lvl in niveis_presentes:
            qtd = len(niveis_dict[lvl])
            if not niveis_regionais:
                niveis_regionais.append(lvl)
            else:
                qtd_pai = len(niveis_dict[niveis_regionais[-1]])
                # Salto típico de região/província para municípios/comunas (ex.: 12 departamentos -> 90+ distritos/comunas no Congo)
                # Exceção: quando o nível intermediário tem estrutura oficial conhecida (ex.: EUA 50 estados -> ~3100 condados; França 18 regiões -> 101 dept -> 332 arrondissements)
                gn_c = contagem_gn_por_pais.get(pais_iso, {})
                tem_sedes_ppla2 = gn_c.get("PPLA2", 0) >= max(5, int(qtd * 0.45))
                tem_sedes_ppla3 = gn_c.get("PPLA3", 0) >= 5 or (pais_iso in ("FR", "DE", "IT", "ES", "PL", "PH", "IN", "CN"))

                if len(niveis_regionais) == 1:
                    # Candidato a Nível 2
                    if qtd <= max(qtd_pai * 12, 120) and (tem_sedes_ppla2 or qtd <= 150):
                        niveis_regionais.append(lvl)
                    elif pais_iso == "US" and lvl == 6:
                        niveis_regionais.append(lvl)
                    else:
                        break
                elif len(niveis_regionais) == 2:
                    # Candidato a Nível 3 (nunca passa do Nível 3)
                    if qtd <= max(qtd_pai * 6, 450) and tem_sedes_ppla3:
                        niveis_regionais.append(lvl)
                    break
                else:
                    break

        mapa_niveis[pais_iso] = {
            lvl_osm: idx + 1
            for idx, lvl_osm in enumerate(niveis_regionais[:3])
        }
    return mapa_niveis


def gerar_geojson():
    geometrias, metadados_poly, arvore_poly = carregar_mascara_terrestre()
    nomes_paises_pt = baixar_nomes_paises_pt()
    relacoes_osm, nos_osm = coletar_fronteiras_openmaptiles_osm()

    print("Baixando base complementar do GeoNames (allCountries)...")
    req = urllib.request.Request(
        URL_GEONAMES, headers={"User-Agent": "AtlasMundialSeculoXXI/10.0"}
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        dados_zip = resp.read()

    contagem_admin_gn = defaultdict(lambda: defaultdict(int))
    pop_pais = defaultdict(int)
    paises_gn = []
    sedes_gn_por_pais_nome = defaultdict(list)
    sedes_gn_por_poligono = defaultdict(list)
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
                    for nm_cand in (colunas[1], colunas[2]):
                        n_c = normalizar_nome(nm_cand)
                        if n_c:
                            sedes_gn_por_pais_nome[(pais_iso, n_c)].append(sede_obj)

                    if fcode in ("PPLC", "PPLA"):
                        p_idx = localizar_poligono_terrestre(lat_s, lng_s, geometrias, arvore_poly)
                        if p_idx is not None:
                            sedes_gn_por_poligono[p_idx].append(sede_obj)
                        if adm1_c:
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

    # Enriquece QIDs do OSM com Wikidata/Wikipédia PT
    qids_osm = set()
    for el in relacoes_osm.values():
        wd = el.get("tags", {}).get("wikidata", "").strip()
        if re.match(r"^Q\d+$", wd):
            qids_osm.add(wd)
    wd_info = enriquecer_lote_wikidata_pt(qids_osm)

    # Agrupa fronteiras OSM válidas (não municipais) por país e admin_level
    rels_por_pais_e_level = defaultdict(lambda: defaultdict(list))
    for osm_id, el in relacoes_osm.items():
        tags = el.get("tags", {})
        center = el.get("center", {})
        if "lat" not in center or "lon" not in center:
            continue
        if tags.get("maritime") == "yes" or tags.get("boundary") != "administrative":
            continue
        if eh_divisao_municipal_osm(tags):
            continue

        try:
            adm_lvl = int(tags.get("admin_level", "0"))
        except ValueError:
            continue
        if adm_lvl not in NIVEIS_OSM_CANDIDATOS:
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

        lat_r = round(float(center["lat"]), 4)
        lng_r = round(float(center["lon"]), 4)
        caps_osm = []
        for m in el.get("members", []):
            if m.get("type") != "node":
                continue
            role = m.get("role")
            no = nos_osm.get(m.get("ref"))
            if not no:
                continue
            if role == "label":
                lat_r = round(float(no["lat"]), 4)
                lng_r = round(float(no["lon"]), 4)
            elif role in ("admin_centre", "capital"):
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

        # Fallback de capital na ordem: OSM -> GeoNames -> Wikidata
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

        if not caps_osm:
            for c_wd in info_wd.get("capitais", []):
                caps_osm.append({
                    "nome": c_wd["nome"],
                    "lat": c_wd["lat"],
                    "lng": c_wd["lng"],
                    "fonte": "WIKIDATA",
                })

        rels_por_pais_e_level[iso][adm_lvl].append({
            "osm_id": osm_id,
            "iso": iso,
            "admin_level_osm": adm_lvl,
            "iso_3166_2": iso_3166_2,
            "nome": nome_pt,
            "nome_local": limpar_prefixo_exibicao(tags.get("name", "") or nome_pt),
            "lat": lat_r,
            "lng": lng_r,
            "wikidata": wd_qid,
            "capitais": caps_osm,
        })

    # Deduz a árvore real de níveis regionais (1, 2, 3) por país a partir das fronteiras OpenMapTiles/OSM
    mapa_niveis_osm = deduzir_mapa_niveis_por_pais(rels_por_pais_e_level, contagem_admin_gn)

    features = []
    vistas_pais = set()
    poligonos_adm1_trancados = set()
    entidades_validadas_por_nivel = defaultdict(list)  # nivel (1,2,3) -> lista de registros validados
    capitais_para_exportar = []

    # =========================================================================
    # ETAPA 0: NÍVEL 0 (PAÍSES) E NÍVEL 4 (TERRITÓRIOS ESPECIAIS)
    # =========================================================================
    for gid, nome, nome_ascii, lat, lng, fcode, pais_iso, pop in paises_gn:
        if pais_iso in vistas_pais:
            continue
        c = contagem_admin_gn[pais_iso]
        eh_territorio_especial = (c["PCLS"] + c["PCLD"] + c["TERR"]) > 0 and (c["PCLI"] + c["PCLIX"]) == 0
        nivel = 4 if eh_territorio_especial else 0
        nome_exibicao = nomes_paises_pt.get(pais_iso) or transliterar_para_portugues(nome)
        lat_t, lng_t, _ = garantir_terra_firme(lat, lng, geometrias, metadados_poly, arvore_poly)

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

    # =========================================================================
    # ETAPAS 1 -> 2 -> 3: CASCATA RÍGIDA DIRIGIDA PELAS FRONTEIRAS + TRAVA DE PAI
    # =========================================================================
    for pais_iso in sorted(vistas_pais):
        c_gn = contagem_admin_gn[pais_iso]
        eh_territorio_especial = (c_gn["PCLS"] + c_gn["PCLD"] + c_gn["TERR"]) > 0 and (c_gn["PCLI"] + c_gn["PCLIX"]) == 0
        if eh_territorio_especial:
            continue

        niveis_osm_pais = mapa_niveis_osm.get(pais_iso, {})
        # Inverte: nivel_atlas (1, 2, 3) -> admin_level_osm
        osm_por_nivel_atlas = {v: k for k, v in niveis_osm_pais.items()}

        pais_validados_n1 = []  # Coordenadas e polígonos de Nível 1 que servem de PAI obrigatório para Nível 2
        pais_validados_n2 = []  # Coordenadas de Nível 2 que servem de PAI obrigatório para Nível 3

        for nivel_atlas in (1, 2, 3):
            # Regra rígida de cascata: se não houve Nível 1 validado, para; se não houve Nível 2 validado, para no 2!
            if nivel_atlas == 2 and not pais_validados_n1:
                break
            if nivel_atlas == 3 and not pais_validados_n2:
                break

            adm_lvl_osm = osm_por_nivel_atlas.get(nivel_atlas)
            candidatos_nivel = []

            if adm_lvl_osm is not None:
                candidatos_nivel = list(rels_por_pais_e_level[pais_iso][adm_lvl_osm])

            # Fallback para GeoNames APENAS se o país não teve fronteiras OSM no Nível 1,
            # ou se um nível superior já validado possui subdivisões regionais oficiais no GeoNames com sedes PPLA/PPLA2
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
                            "wikidata": "",
                            "capitais": caps_g,
                        })
                else:
                    # Sem fronteira regional neste nível -> encerra a cascata para este país!
                    break

            vistos_no_nivel = set()
            for reg in sorted(candidatos_nivel, key=lambda r: (0 if r.get("iso_3166_2") else 1, -len(r.get("capitais", [])), str(r["osm_id"]))):
                nm_norm = normalizar_nome(reg["nome"])
                if not nm_norm or nm_norm in vistos_no_nivel:
                    continue

                # Garante ponto em terra firme (nunca mar/lago/rio)
                lat_t, lng_t, poly_idx = garantir_terra_firme(reg["lat"], reg["lng"], geometrias, metadados_poly, arvore_poly)

                # Trava espacial no Nível 1 para não duplicar o mesmo polígono ADM1
                eh_reforma = bool(reg.get("iso_3166_2"))
                if nivel_atlas == 1 and poly_idx is not None:
                    if poly_idx in poligonos_adm1_trancados and not eh_reforma:
                        continue

                # Validação de pertencimento ao PAI superior
                if nivel_atlas == 2:
                    # Verifica se está contido no mesmo polígono ADM1 pai ou próximo a um pai validado
                    pertence_a_pai_n1 = any(
                        (poly_idx is not None and p_poly == poly_idx) or distancia_km(lat_t, lng_t, p_lat, p_lng) < 450.0
                        for p_lat, p_lng, p_poly in pais_validados_n1
                    )
                    if not pertence_a_pai_n1:
                        continue
                elif nivel_atlas == 3:
                    pertence_a_pai_n2 = any(
                        distancia_km(lat_t, lng_t, p2_lat, p2_lng) < 180.0
                        for p2_lat, p2_lng in pais_validados_n2
                    )
                    if not pertence_a_pai_n2:
                        continue

                # Garante que toda região validada tenha sua capital em terra firme (OSM -> GeoNames -> Wikidata)
                caps_validadas = []
                for cap in reg.get("capitais", []):
                    c_lat, c_lng, _ = garantir_terra_firme(cap["lat"], cap["lng"], geometrias, metadados_poly, arvore_poly, poly_idx_forcado=poly_idx)
                    caps_validadas.append({
                        "nome": cap["nome"],
                        "lat": c_lat,
                        "lng": c_lng,
                    })

                if not caps_validadas and nivel_atlas == 1 and poly_idx is not None and poly_idx in sedes_gn_por_poligono:
                    s_top = sorted(sedes_gn_por_poligono[poly_idx], key=lambda x: -x["pop"])[0]
                    c_lat, c_lng, _ = garantir_terra_firme(s_top["lat"], s_top["lng"], geometrias, metadados_poly, arvore_poly, poly_idx_forcado=poly_idx)
                    caps_validadas.append({
                        "nome": transliterar_para_portugues(s_top["nome"]),
                        "lat": c_lat,
                        "lng": c_lng,
                    })

                # Se ainda não achou capital em Nível 2 ou 3, busca sede GeoNames pelo nome da região (ex.: Arrondissement de Soissons -> Soissons)
                if not caps_validadas and nivel_atlas in (2, 3):
                    for n_busca in (nm_norm, normalizar_nome(reg.get("nome_local", ""))):
                        if n_busca and (pais_iso, n_busca) in sedes_gn_por_pais_nome:
                            s_cand = sorted(sedes_gn_por_pais_nome[(pais_iso, n_busca)], key=lambda x: -x["pop"])[0]
                            c_lat, c_lng, _ = garantir_terra_firme(s_cand["lat"], s_cand["lng"], geometrias, metadados_poly, arvore_poly)
                            caps_validadas.append({
                                "nome": transliterar_para_portugues(s_cand["nome"]),
                                "lat": c_lat,
                                "lng": c_lng,
                            })
                            break

                cap_principal = caps_validadas[0] if caps_validadas else None
                lat_rotulo, lng_rotulo = afastar_rotulo_da_capital(
                    lat_t,
                    lng_t,
                    cap_principal["lat"] if cap_principal else None,
                    cap_principal["lng"] if cap_principal else None,
                    poly_idx,
                    geometrias,
                )

                vistos_no_nivel.add(nm_norm)
                if nivel_atlas == 1:
                    if poly_idx is not None and not eh_reforma:
                        poligonos_adm1_trancados.add(poly_idx)
                    pais_validados_n1.append((lat_rotulo, lng_rotulo, poly_idx))
                elif nivel_atlas == 2:
                    pais_validados_n2.append((lat_rotulo, lng_rotulo))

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

    # Exporta o pacote sincronizado para atualizar_capitais.py
    with open(ARQUIVO_CACHE_CASCATA, "w", encoding="utf-8") as f_cache:
        json.dump(
            {
                "paises_validos": sorted(vistas_pais),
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
        f"Concluído v10.0: {len(features)} rótulos salvos em {ARQUIVO_SAIDA} | "
        f"{len(capitais_para_exportar)} capitais regionais preparadas em cascata."
    )


if __name__ == "__main__":
    gerar_geojson()
