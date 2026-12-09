import io
import json
import math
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
ARQUIVO_CACHE_TRIANGULACAO = "_triangulacao_adm1.json"

# Classes ontológicas Wikidata (P31) usadas SOMENTE no desempate quando OSM, Wikidata e GeoNames divergem
CLASSES_WD_NIVEL_0 = {"Q6256", "Q3624078"}  # País / Estado soberano
CLASSES_WD_NIVEL_4 = {"Q161243", "Q46395", "Q1763527", "Q783733"}  # Território dependente / ultramarino
CLASSES_WD_NIVEL_1 = {"Q10864048", "Q1799794", "Q843752"}  # Subdivisão administrativa de 1º nível
CLASSES_WD_NIVEL_2 = {"Q13220204", "Q56061"}  # Subdivisão administrativa de 2º nível
CLASSES_WD_NIVEL_3 = {"Q13221722"}  # Subdivisão administrativa de 3º nível


def normalizar_nome(texto):
    if not texto:
        return ""
    texto = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    texto = re.sub(r"\s*\([^)]*\)", "", texto)
    texto = re.sub(
        r"^(Wilaya|Provincia|Province|Estado|Region|Prefecture|Oblast|Distrito|Departement|Departamento|Department|Cercle|Governorate|Gouvernorat|Comuna|Commune|Municipio|Municipality|County|Condado)\s+(de\s+la|de\s+las|de\s+los|de|del|do|da|dos|das|des|du|of|d')?\s*",
        "",
        texto,
        flags=re.IGNORECASE,
    )
    texto = re.sub(
        r"\s+(Province|Provincia|State|Estado|Region|Prefecture|Oblast|District|Distrito|Department|Departamento|Departement|Governorate|County|Condado|Commune|Comuna|ili|Buyuksehir Belediyesi)$",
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
        r"^(Região|Region|Région|Wilaya|Provincia|Província|Province|Estado|Département|Departamento|Department|Governorate|Gouvernorat)\s+(de\s+la|de\s+las|de\s+los|de|del|do|da|dos|das|des|du|of|d')?\s*",
        "",
        texto,
        flags=re.IGNORECASE,
    ).strip()
    limpo = re.sub(
        r"\s+(Province|Província|Provincia|State|Estado|Region|Região|Région|Department|Departamento|Département|Governorate|County|District|Distrito|Prefecture|Oblast)$",
        "",
        limpo,
        flags=re.IGNORECASE,
    ).strip()
    return limpo or texto


def transliterar_para_portugues(texto):
    """Traduz termos geográficos residuais e adapta transliterações estrangeiras ao português."""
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
    """Eleição hierárquica do nome mais correto em português entre Wikidata, Wikipédia PT, OSM e GeoNames."""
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


def resolver_divergencia_nivel_wikidata(pares_divergentes):
    """Acionado SOMENTE quando OSM, Wikidata e GeoNames divergem sobre o nível (0, 1, 2, 3 ou 4)."""
    if not pares_divergentes:
        return {}
    print(f"Juiz de Desempate: consultando {len(pares_divergentes)} casos com divergência entre fontes...")
    decisoes = {}
    lista = sorted(set(pares_divergentes))
    tamanho_lote = 50
    for i in range(0, len(lista), tamanho_lote):
        lote = lista[i : i + tamanho_lote]
        blocos = []
        for iso, nome in lote:
            nome_esc = nome.replace('"', '\\"')
            blocos.append(
                f'{{ ?item rdfs:label "{nome_esc}"@en . ?item wdt:P17 ?c . ?c wdt:P297 "{iso}" . BIND("{iso}|{nome_esc}" AS ?chave) }}'
            )
            blocos.append(
                f'{{ ?item rdfs:label "{nome_esc}"@pt . ?item wdt:P17 ?c . ?c wdt:P297 "{iso}" . BIND("{iso}|{nome_esc}" AS ?chave) }}'
            )
        query = f"""
        SELECT DISTINCT ?chave ?classe ?ptLabel WHERE {{
          {" UNION ".join(blocos)}
          OPTIONAL {{ ?item wdt:P31/wdt:P279* ?classe . }}
          OPTIONAL {{
            ?item rdfs:label ?ptLabel .
            FILTER(LANG(?ptLabel) = "pt" || LANG(?ptLabel) = "pt-br")
          }}
        }}
        """
        url = URL_WIKIDATA_SPARQL + "?format=json&query=" + urllib.parse.quote(query)
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "AtlasMundialSeculoXXI/8.0 (https://github.com/adminjoaoperes/meunavegadoratlas)",
                "Accept": "application/sparql-results+json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                dados = json.loads(resp.read().decode("utf-8"))
            agrupado = defaultdict(lambda: {"classes": set(), "pt": ""})
            for b in dados.get("results", {}).get("bindings", []):
                chave = b.get("chave", {}).get("value", "")
                cls_uri = b.get("classe", {}).get("value", "")
                cls_qid = cls_uri.rsplit("/", 1)[-1] if cls_uri else ""
                pt_lbl = b.get("ptLabel", {}).get("value", "")
                if "|" in chave:
                    if cls_qid:
                        agrupado[chave]["classes"].add(cls_qid)
                    if pt_lbl and not pt_lbl.startswith("Q"):
                        agrupado[chave]["pt"] = limpar_prefixo_exibicao(pt_lbl)

            for chave, info in agrupado.items():
                iso_k, nome_k = chave.split("|", 1)
                classes = info["classes"]
                nivel_decidido = None
                if classes & CLASSES_WD_NIVEL_4:
                    nivel_decidido = 4
                elif classes & CLASSES_WD_NIVEL_0:
                    nivel_decidido = 0
                elif classes & CLASSES_WD_NIVEL_1:
                    nivel_decidido = 1
                elif classes & CLASSES_WD_NIVEL_2:
                    nivel_decidido = 2
                elif classes & CLASSES_WD_NIVEL_3:
                    nivel_decidido = 3
                decisoes[(iso_k, nome_k)] = {
                    "nivel": nivel_decidido,
                    "nome_pt": info["pt"],
                }
        except Exception as e:
            print(f"Aviso desempate lote {i // tamanho_lote + 1}: {e}")
        time.sleep(0.35)
    return decisoes


def traduzir_lote_wikidata_pt(pares_pais_nome):
    traducoes = {}
    lista = sorted(set(pares_pais_nome))
    tamanho_lote = 50
    for i in range(0, len(lista), tamanho_lote):
        lote = lista[i : i + tamanho_lote]
        blocos_union = []
        for iso, nome in lote:
            nome_esc = nome.replace('"', '\\"')
            blocos_union.append(
                f'{{ ?item rdfs:label "{nome_esc}"@en . ?item wdt:P17 ?c . ?c wdt:P297 "{iso}" . BIND("{iso}|{nome_esc}" AS ?chave) }}'
            )
            blocos_union.append(
                f'{{ ?item rdfs:label "{nome_esc} Province"@en . ?item wdt:P17 ?c . ?c wdt:P297 "{iso}" . BIND("{iso}|{nome_esc}" AS ?chave) }}'
            )
            blocos_union.append(
                f'{{ ?item rdfs:label "{nome_esc} Region"@en . ?item wdt:P17 ?c . ?c wdt:P297 "{iso}" . BIND("{iso}|{nome_esc}" AS ?chave) }}'
            )
        query = f"""
        SELECT DISTINCT ?chave ?ptLabel ?wikiPtTitle WHERE {{
          {" UNION ".join(blocos_union)}
          OPTIONAL {{
            ?item rdfs:label ?ptLabel .
            FILTER(LANG(?ptLabel) = "pt" || LANG(?ptLabel) = "pt-br")
          }}
          OPTIONAL {{
            ?sitelink schema:about ?item ;
                      schema:isPartOf <https://pt.wikipedia.org/> ;
                      schema:name ?wikiPtTitle .
          }}
        }}
        """
        url = URL_WIKIDATA_SPARQL + "?format=json&query=" + urllib.parse.quote(query)
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "AtlasMundialSeculoXXI/8.0 (https://github.com/adminjoaoperes/meunavegadoratlas)",
                "Accept": "application/sparql-results+json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                dados = json.loads(resp.read().decode("utf-8"))
            for b in dados.get("results", {}).get("bindings", []):
                chave = b.get("chave", {}).get("value", "")
                pt_lbl = b.get("ptLabel", {}).get("value", "")
                wiki_pt = b.get("wikiPtTitle", {}).get("value", "")
                if wiki_pt:
                    wiki_pt = re.sub(r"\s*\([^)]*\)", "", wiki_pt).strip()
                escolhido = escolher_melhor_nome_pt(wiki_pt=wiki_pt, wd_pt=pt_lbl)
                if "|" in chave and escolhido:
                    iso_k, nome_k = chave.split("|", 1)
                    traducoes[(iso_k, nome_k)] = escolhido
        except Exception as e:
            print(f"Aviso tradução lote Wikidata/Wikipedia {i // tamanho_lote + 1}: {e}")
        time.sleep(0.35)
    return traducoes


def carregar_grade_poligonos_adm1():
    print("Baixando grade global de fronteiras ADM1 (geoBoundaries CGAZ)...")
    req = urllib.request.Request(
        URL_GEOBOUNDARIES_ADM1,
        headers={"User-Agent": "AtlasMundialSeculoXXI/8.0"},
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
                "lat_interna": round(float(ponto_interno.y), 5),
                "lng_interna": round(float(ponto_interno.x), 5),
            })
        except Exception:
            continue

    arvore = STRtree(geometrias)
    print(f"Grade espacial carregada: {len(geometrias)} polígonos ADM1 indexados.")
    return geometrias, metadados, arvore


def localizar_poligono(lat, lng, geometrias, arvore):
    pt = Point(lng, lat)
    candidatos = arvore.query(pt)
    for idx in candidatos:
        if geometrias[idx].contains(pt):
            return int(idx)
    buffer_pt = pt.buffer(0.015)
    candidatos_buf = arvore.query(buffer_pt)
    melhor_idx = None
    menor_dist = 999.0
    for idx in candidatos_buf:
        d = geometrias[idx].distance(pt)
        if d < menor_dist:
            menor_dist = d
            melhor_idx = int(idx)
    return melhor_idx


def ajustar_ponto_no_poligono(lat, lng, poly_idx, geometrias, metadados, capitais_lista):
    pt = Point(lng, lat)
    geom = geometrias[poly_idx]
    meta = metadados[poly_idx]

    if not geom.contains(pt):
        lat, lng = meta["lat_interna"], meta["lng_interna"]

    for cap in capitais_lista:
        c_lat, c_lng = cap.get("lat"), cap.get("lng")
        if c_lat is not None and c_lng is not None:
            if distancia_km(lat, lng, c_lat, c_lng) < 20.0:
                candidato_norte = Point(lng, lat + 0.15)
                candidato_sul = Point(lng, lat - 0.15)
                if geom.contains(candidato_norte):
                    lat = round(lat + 0.15, 5)
                elif geom.contains(candidato_sul):
                    lat = round(lat - 0.15, 5)
                break

    return round(lat, 5), round(lng, 5)


def ajustar_ponto_subdivisao_local(lat, lng, geometrias, arvore, sedes_proximas, raio_anti_colisao_km=8.0, passo_graus=0.05):
    pt = Point(lng, lat)
    poly_idx = localizar_poligono(lat, lng, geometrias, arvore)

    if poly_idx is not None:
        geom = geometrias[poly_idx]
        if not geom.contains(pt):
            pt_terra = geom.representative_point()
            if geom.distance(pt) < 0.25:
                for dx, dy in [(0.03, 0), (-0.03, 0), (0, 0.03), (0, -0.03), (0.06, 0.06), (-0.06, -0.06)]:
                    cand = Point(lng + dx, lat + dy)
                    if geom.contains(cand):
                        pt_terra = cand
                        break
            lat, lng = float(pt_terra.y), float(pt_terra.x)

        for s_lat, s_lng in sedes_proximas:
            if distancia_km(lat, lng, s_lat, s_lng) < raio_anti_colisao_km:
                for dy in (passo_graus, -passo_graus):
                    cand = Point(lng, lat + dy)
                    if geom.contains(cand):
                        lat = lat + dy
                        break
                break

    return round(lat, 5), round(lng, 5)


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
            "User-Agent": "AtlasMundialSeculoXXI/8.0 (https://github.com/adminjoaoperes/meunavegadoratlas)",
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


def consultar_overpass_bloco(bbox_str, nome_bloco):
    query_leve = f"""
    [out:json][timeout:60][bbox:{bbox_str}];
    relation["boundary"="administrative"]["admin_level"="4"]->.rels;
    .rels out body center;
    node(r.rels:"admin_centre");
    out tags center;
    node(r.rels:"capital");
    out tags center;
    node(r.rels:"label");
    out tags center;
    """
    payload = urllib.parse.urlencode({"data": query_leve}).encode("utf-8")

    for tentativa in range(1, 5):
        endpoint = OVERPASS_ENDPOINTS[(tentativa - 1) % len(OVERPASS_ENDPOINTS)]
        try:
            req = urllib.request.Request(
                endpoint,
                data=payload,
                headers={"User-Agent": "AtlasMundialSeculoXXI/8.0"},
            )
            with urllib.request.urlopen(req, timeout=75) as resp:
                texto = resp.read().decode("utf-8").strip()
                if not texto.startswith("{"):
                    raise ValueError("Resposta vazia/não-JSON do Overpass")
                dados = json.loads(texto)
            elementos = dados.get("elements", [])
            n_rels = sum(1 for e in elementos if e.get("type") == "relation")
            n_nodes = sum(1 for e in elementos if e.get("type") == "node")
            print(f"Overpass [{nome_bloco}]: {n_rels} relações e {n_nodes} nós.")
            return elementos
        except Exception as e:
            espera = 5 * tentativa
            print(f"Retentativa {tentativa}/4 Overpass [{nome_bloco}] após {espera}s ({e})")
            time.sleep(espera)

    print(f"AVISO: Bloco [{nome_bloco}] usará complemento automático do GeoNames.")
    return []


def adicionar_capital_unica(lista_caps, nome, lat, lng):
    if not nome or lat is None or lng is None:
        return
    nm_novo = normalizar_nome(nome)
    for c in lista_caps:
        if normalizar_nome(c["nome"]) == nm_novo:
            return
        if distancia_km(lat, lng, c["lat"], c["lng"]) < 15.0:
            return
    lista_caps.append({
        "nome": nome,
        "lat": round(float(lat), 5),
        "lng": round(float(lng), 5),
    })


def coletar_triangulacao_osm_wikidata():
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

    print(f"Total único: {len(relacoes_por_id)} relações OSM e {len(nos_osm)} nós.")

    qids = set()
    for el in relacoes_por_id.values():
        wd = el.get("tags", {}).get("wikidata", "").strip()
        if re.match(r"^Q\d+$", wd):
            qids.add(wd)

    wd_info = {}
    lista_qids = sorted(qids)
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
                "User-Agent": "AtlasMundialSeculoXXI/8.0 (https://github.com/adminjoaoperes/meunavegadoratlas)",
                "Accept": "application/sparql-results+json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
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
                    cap_lng = round(float(m.group(1)), 5)
                    cap_lat = round(float(m.group(2)), 5)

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
                        adicionar_capital_unica(atual["capitais"], melhor_cap, cap_lat, cap_lng)
        except Exception as e:
            print(f"Aviso lote QIDs Wikidata {i // tamanho_lote + 1}: {e}")
        time.sleep(0.3)

    registros_triangulados = []
    for osm_id, el in relacoes_por_id.items():
        tags = el.get("tags", {})
        center = el.get("center", {})
        if "lat" not in center or "lon" not in center:
            continue
        if tags.get("maritime") == "yes" or tags.get("boundary") != "administrative":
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

        nome_final_pt = escolher_melhor_nome_pt(
            wiki_pt=info_wd.get("wiki_pt", ""),
            wd_pt=info_wd.get("wd_pt", ""),
            osm_pt=tags.get("name:pt", ""),
            osm_local=tags.get("name") or tags.get("int_name") or "",
        )
        if not nome_final_pt:
            continue

        lat_rotulo = round(float(center["lat"]), 5)
        lng_rotulo = round(float(center["lon"]), 5)

        capitais_reg = []
        for m in el.get("members", []):
            if m.get("type") != "node":
                continue
            role = m.get("role")
            no = nos_osm.get(m.get("ref"))
            if not no:
                continue
            if role == "label":
                lat_rotulo = round(float(no["lat"]), 5)
                lng_rotulo = round(float(no["lon"]), 5)
            elif role in ("admin_centre", "capital"):
                ntags = no.get("tags", {})
                c_nome = escolher_melhor_nome_pt(
                    osm_pt=ntags.get("name:pt", ""),
                    osm_local=ntags.get("name") or ntags.get("int_name") or "",
                )
                adicionar_capital_unica(capitais_reg, c_nome, no["lat"], no["lon"])

        for cap_wd in info_wd.get("capitais", []):
            adicionar_capital_unica(capitais_reg, cap_wd["nome"], cap_wd["lat"], cap_wd["lng"])

        cap_principal = capitais_reg[0] if capitais_reg else {}
        registros_triangulados.append({
            "osm_id": osm_id,
            "iso": iso,
            "iso_3166_2": iso_3166_2,
            "nome": nome_final_pt,
            "nome_local": limpar_prefixo_exibicao(tags.get("name", "") or nome_final_pt),
            "lat": lat_rotulo,
            "lng": lng_rotulo,
            "wikidata": wd_qid,
            "capitais": capitais_reg,
            "cap_nome": cap_principal.get("nome", ""),
            "cap_lat": cap_principal.get("lat"),
            "cap_lng": cap_principal.get("lng"),
        })

    return registros_triangulados


def gerar_geojson():
    geometrias, metadados_poly, arvore_poly = carregar_grade_poligonos_adm1()
    nomes_paises_pt = baixar_nomes_paises_pt()
    registros_osm = coletar_triangulacao_osm_wikidata()

    print("Baixando base completa do GeoNames (allCountries)...")
    req = urllib.request.Request(
        URL_GEONAMES, headers={"User-Agent": "AtlasMundialSeculoXXI/8.0"}
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        dados_zip = resp.read()

    contagem_admin = defaultdict(lambda: defaultdict(int))
    contagem_sedes = defaultdict(lambda: defaultdict(int))
    sedes_adm1_geonames = defaultdict(set)
    sedes_por_poligono = defaultdict(list)
    sedes_por_codigo_adm1 = defaultdict(list)
    sedes_locais_por_chave = defaultdict(list)
    pop_pais = defaultdict(int)
    adm2_nomes_por_pais = defaultdict(list)
    entidades_admin = []

    with zipfile.ZipFile(io.BytesIO(dados_zip)) as zf:
        with zf.open("allCountries.txt") as f:
            for linha_bytes in f:
                colunas = linha_bytes.decode("utf-8").rstrip("\r\n").split("\t")
                if len(colunas) < 15:
                    continue

                feature_class = colunas[6]
                feature_code = colunas[7]
                pais_iso = colunas[8]
                if not pais_iso:
                    continue

                if feature_class == "P" and feature_code in ("PPLC", "PPLA", "PPLA2", "PPLA3", "PPLA4"):
                    contagem_sedes[pais_iso][feature_code] += 1
                    lat_s = round(float(colunas[4]), 5)
                    lng_s = round(float(colunas[5]), 5)
                    pop_s = int(colunas[14] or 0)
                    adm1_cod = colunas[10]
                    adm2_cod = colunas[11]
                    adm3_cod = colunas[12]

                    if feature_code in ("PPLC", "PPLA"):
                        if adm1_cod:
                            sedes_por_codigo_adm1[(pais_iso, adm1_cod)].append((colunas[1], lat_s, lng_s, pop_s))
                        p_idx = localizar_poligono(lat_s, lng_s, geometrias, arvore_poly)
                        if p_idx is not None:
                            sedes_por_poligono[p_idx].append((colunas[1], lat_s, lng_s, pop_s))
                        for c_nm in (colunas[1], colunas[2]):
                            n_c = normalizar_nome(c_nm)
                            if n_c:
                                sedes_adm1_geonames[pais_iso].add(n_c)
                    elif feature_code == "PPLA2" and adm1_cod and adm2_cod:
                        sedes_locais_por_chave[(pais_iso, adm1_cod, adm2_cod, "")].append((lat_s, lng_s))
                    elif feature_code == "PPLA3" and adm1_cod and adm2_cod and adm3_cod:
                        sedes_locais_por_chave[(pais_iso, adm1_cod, adm2_cod, adm3_cod)].append((lat_s, lng_s))
                    continue

                if feature_class != "A":
                    continue

                if feature_code in ("PCLI", "PCLIX", "PCLS", "PCLD", "TERR", "ADM1", "ADM2", "ADM3", "ADM4"):
                    contagem_admin[pais_iso][feature_code] += 1

                if feature_code in ("PCLI", "PCLIX", "PCLS", "PCLD", "TERR"):
                    pop_pais[pais_iso] = max(pop_pais[pais_iso], int(colunas[14] or 0))

                if feature_code == "ADM2":
                    adm2_nomes_por_pais[pais_iso].append(colunas[2] or colunas[1])

                if feature_code in ("PCLI", "PCLIX", "PCLS", "PCLD", "TERR", "ADM1", "ADM2", "ADM3"):
                    entidades_admin.append((
                        colunas[0],
                        colunas[1],
                        colunas[2],
                        round(float(colunas[4]), 5),
                        round(float(colunas[5]), 5),
                        feature_code,
                        pais_iso,
                        colunas[10],
                        colunas[11],
                        colunas[12],
                        int(colunas[14] or 0),
                    ))

    estrutura_pais = {}
    for pais_iso, c in contagem_admin.items():
        n2, n3, n4 = c["ADM2"], c["ADM3"], c["ADM4"]
        nomes_adm2 = adm2_nomes_por_pais[pais_iso]
        qtd_division = sum(1 for nm in nomes_adm2 if nm.lower().endswith(" division"))
        eh_pais_de_divisions = len(nomes_adm2) > 0 and (qtd_division / len(nomes_adm2)) >= 0.4

        if eh_pais_de_divisions and n3 >= 10:
            estrutura_pais[pais_iso] = "PULA_ADM2_USA_ADM3"
        elif 2 <= n2 <= 4000 and (n3 >= 30 or n4 >= 30):
            estrutura_pais[pais_iso] = "USA_ADM2"
        else:
            estrutura_pais[pais_iso] = "APENAS_ADM1"

    features = []
    vistas_pais = set()
    poligonos_trancados = set()
    adm1_vistos_norm = set()
    adm1_coords_por_nome = defaultdict(list)
    adm1_pai_valido = set()  # Guarda (pais_iso, adm1_code) validados como pai obrigatório para Nível 2 e 3
    adm2_pai_valido = set()  # Guarda (pais_iso, adm1_code, adm2_code) validados como pai obrigatório para Nível 3
    chaves_subdivisoes_trancadas = set()

    # 1. Nível 0 (Países) e Nível 4 (Territórios Especiais) — Raiz da Hierarquia
    for gid, nome, nome_ascii, lat, lng, fcode, pais_iso, adm1, adm2, adm3, pop in entidades_admin:
        if fcode not in ("PCLI", "PCLIX", "PCLS", "PCLD", "TERR"):
            continue
        if pais_iso in vistas_pais:
            continue

        c = contagem_admin[pais_iso]
        eh_territorio_especial = (c["PCLS"] + c["PCLD"] + c["TERR"]) > 0 and (c["PCLI"] + c["PCLIX"]) == 0
        nivel = 4 if eh_territorio_especial else 0
        nome_exibicao = nomes_paises_pt.get(pais_iso) or transliterar_para_portugues(nome)
        lat, lng = ajustar_ponto_subdivisao_local(lat, lng, geometrias, arvore_poly, [], raio_anti_colisao_km=0)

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
            "geometry": {"type": "Point", "coordinates": [lng, lat]},
        })

    adm1_oficiais_geonames = defaultdict(set)
    adm1_codigo_por_nome = {}
    for gid, nome, nome_ascii, lat, lng, fcode, pais_iso, adm1, adm2, adm3, pop in entidades_admin:
        if fcode == "ADM1":
            for cand in (nome, nome_ascii, limpar_prefixo_exibicao(nome), limpar_prefixo_exibicao(nome_ascii)):
                n_cand = normalizar_nome(cand)
                if n_cand:
                    adm1_oficiais_geonames[pais_iso].add(n_cand)
                    if adm1:
                        adm1_codigo_por_nome[(pais_iso, n_cand)] = adm1

    qtd_osm_por_pais = defaultdict(int)
    for reg in registros_osm:
        qtd_osm_por_pais[reg["iso"]] += 1

    # Detecta divergências de nível no OSM antes de trancar
    pares_divergentes_osm = []
    for reg in registros_osm:
        pais_iso = reg["iso"]
        oficiais_pais = adm1_oficiais_geonames.get(pais_iso, set())
        nm_norm = normalizar_nome(reg["nome"])
        nm_local_norm = normalizar_nome(reg.get("nome_local", ""))
        pais_inflado = len(oficiais_pais) >= 4 and qtd_osm_por_pais[pais_iso] > (len(oficiais_pais) * 1.6)
        if pais_inflado and not reg.get("iso_3166_2") and nm_norm not in oficiais_pais and nm_local_norm not in oficiais_pais:
            pares_divergentes_osm.append((pais_iso, reg.get("nome_local") or reg["nome"]))

    decisoes_desempate_osm = resolver_divergencia_nivel_wikidata(pares_divergentes_osm)

    # 2. Nível 1 (OSM + Wikidata + Desempate Condicional) — Depende do País Pai + Trava Espacial ADM1
    registros_ordenados = sorted(
        registros_osm,
        key=lambda r: (
            0 if r.get("iso_3166_2") else 1,
            -len(r.get("capitais", [])),
            str(r.get("osm_id", "")),
        ),
    )
    registros_adm1_validados = []

    for reg in registros_ordenados:
        pais_iso = reg["iso"]
        if pais_iso not in vistas_pais:
            continue

        c = contagem_admin[pais_iso]
        eh_territorio_especial = (c["PCLS"] + c["PCLD"] + c["TERR"]) > 0 and (c["PCLI"] + c["PCLIX"]) == 0
        eh_micro_entidade = eh_territorio_especial or (c["ADM2"] == 0 and pop_pais[pais_iso] < 250000)
        if eh_micro_entidade:
            continue

        nm_norm = normalizar_nome(reg["nome"])
        nm_local_norm = normalizar_nome(reg.get("nome_local", ""))
        cap_norm = normalizar_nome(reg.get("cap_nome", ""))
        if not nm_norm:
            continue

        oficiais_pais = adm1_oficiais_geonames.get(pais_iso, set())
        sedes_pais = sedes_adm1_geonames.get(pais_iso, set())
        pais_inflado_no_osm = len(oficiais_pais) >= 4 and qtd_osm_por_pais[pais_iso] > (len(oficiais_pais) * 1.6)

        nivel_resolvido = 1
        if pais_inflado_no_osm and not reg.get("iso_3166_2"):
            bate_nome = (nm_norm in oficiais_pais) or (nm_local_norm in oficiais_pais)
            bate_capital = bool(cap_norm and cap_norm in sedes_pais)
            if not bate_nome and not bate_capital:
                chave_div = (pais_iso, reg.get("nome_local") or reg["nome"])
                decisao = decisoes_desempate_osm.get(chave_div, {})
                nivel_resolvido = decisao.get("nivel") or 2
                if decisao.get("nome_pt"):
                    reg["nome"] = decisao["nome_pt"]
                    nm_norm = normalizar_nome(reg["nome"])

        if nivel_resolvido != 1:
            if (pais_iso, nm_norm) not in adm1_vistos_norm:
                r_lat, r_lng = ajustar_ponto_subdivisao_local(
                    reg["lat"], reg["lng"], geometrias, arvore_poly, [], raio_anti_colisao_km=8.0
                )
                features.append({
                    "type": "Feature",
                    "properties": {
                        "id": f"osm_{reg['osm_id']}",
                        "nome": reg["nome"].upper(),
                        "pais": pais_iso,
                        "nivel": nivel_resolvido,
                        "pop": 15000,
                    },
                    "geometry": {"type": "Point", "coordinates": [r_lng, r_lat]},
                })
            continue

        poly_idx = None
        if reg.get("cap_lat") is not None and reg.get("cap_lng") is not None:
            poly_idx = localizar_poligono(reg["cap_lat"], reg["cap_lng"], geometrias, arvore_poly)
        if poly_idx is None:
            poly_idx = localizar_poligono(reg["lat"], reg["lng"], geometrias, arvore_poly)

        eh_reforma_nova = bool(reg.get("iso_3166_2") and (pais_iso, nm_norm) not in adm1_vistos_norm)
        if poly_idx is not None:
            if poly_idx in poligonos_trancados and not eh_reforma_nova:
                continue
        elif (pais_iso, nm_norm) in adm1_vistos_norm:
            continue

        caps_regionais = list(reg.get("capitais", []))
        if poly_idx is not None and poly_idx in sedes_por_poligono and not caps_regionais:
            sedes_poly_ord = sorted(sedes_por_poligono[poly_idx], key=lambda x: -x[3])
            for s_nome, s_lat, s_lng, _ in sedes_poly_ord:
                s_nome_pt = transliterar_para_portugues(s_nome)
                adicionar_capital_unica(caps_regionais, s_nome_pt, s_lat, s_lng)

        reg["capitais"] = caps_regionais
        if caps_regionais:
            reg["cap_nome"] = caps_regionais[0]["nome"]
            reg["cap_lat"] = caps_regionais[0]["lat"]
            reg["cap_lng"] = caps_regionais[0]["lng"]

        if poly_idx is not None and not eh_reforma_nova:
            reg["lat"], reg["lng"] = ajustar_ponto_no_poligono(
                reg["lat"], reg["lng"], poly_idx, geometrias, metadados_poly, caps_regionais
            )
            poligonos_trancados.add(poly_idx)

        adm1_vistos_norm.add((pais_iso, nm_norm))
        if nm_local_norm:
            adm1_vistos_norm.add((pais_iso, nm_local_norm))
        adm1_coords_por_nome[(pais_iso, nm_norm)].append((reg["lat"], reg["lng"]))

        # Registra este ADM1 como PAI VÁLIDO para liberar seus filhos de Nível 2 e 3
        cod_adm1_gn = adm1_codigo_por_nome.get((pais_iso, nm_norm)) or adm1_codigo_por_nome.get((pais_iso, nm_local_norm))
        if cod_adm1_gn:
            adm1_pai_valido.add((pais_iso, cod_adm1_gn))

        reg["poly_idx"] = None if eh_reforma_nova else poly_idx
        registros_adm1_validados.append(reg)

        features.append({
            "type": "Feature",
            "properties": {
                "id": f"osm_{reg['osm_id']}",
                "nome": reg["nome"].upper(),
                "pais": pais_iso,
                "nivel": 1,
                "pop": 50000,
            },
            "geometry": {"type": "Point", "coordinates": [reg["lng"], reg["lat"]]},
        })

    # 3. Complemento Nível 1 (GeoNames -> Wikidata/Wikipedia PT -> Trava Espacial ADM1)
    candidatos_fallback_adm1 = []
    pares_para_traduzir = []

    for gid, nome, nome_ascii, lat, lng, fcode, pais_iso, adm1, adm2, adm3, pop in entidades_admin:
        if fcode != "ADM1" or pais_iso not in vistas_pais:
            continue
        c = contagem_admin[pais_iso]
        eh_territorio_especial = (c["PCLS"] + c["PCLD"] + c["TERR"]) > 0 and (c["PCLI"] + c["PCLIX"]) == 0
        eh_micro_entidade = eh_territorio_especial or (c["ADM2"] == 0 and pop_pais[pais_iso] < 250000)
        if eh_micro_entidade:
            continue

        nm_norm = normalizar_nome(nome_ascii or nome)
        if not nm_norm:
            continue

        poly_idx = localizar_poligono(lat, lng, geometrias, arvore_poly)
        if poly_idx is not None and poly_idx in poligonos_trancados:
            if adm1:
                adm1_pai_valido.add((pais_iso, adm1))
            continue
        if (pais_iso, nm_norm) in adm1_vistos_norm:
            if adm1:
                adm1_pai_valido.add((pais_iso, adm1))
            continue

        nome_limpo_en = limpar_prefixo_exibicao(nome_ascii or nome)
        pares_para_traduzir.append((pais_iso, nome_limpo_en))
        candidatos_fallback_adm1.append((gid, nome, nome_ascii, lat, lng, pais_iso, adm1, pop, poly_idx, nome_limpo_en))

    traducoes_pt_fallback = traduzir_lote_wikidata_pt(pares_para_traduzir)

    for gid, nome, nome_ascii, lat, lng, pais_iso, adm1, pop, poly_idx, nome_limpo_en in candidatos_fallback_adm1:
        nm_norm = normalizar_nome(nome_ascii or nome)
        if poly_idx is not None and poly_idx in poligonos_trancados:
            if adm1:
                adm1_pai_valido.add((pais_iso, adm1))
            continue
        if (pais_iso, nm_norm) in adm1_vistos_norm:
            if adm1:
                adm1_pai_valido.add((pais_iso, adm1))
            continue

        nome_pt_final = escolher_melhor_nome_pt(
            wd_pt=traducoes_pt_fallback.get((pais_iso, nome_limpo_en), ""),
            geonames_nome=nome_limpo_en,
        )

        caps_gn = []
        if poly_idx is not None and poly_idx in sedes_por_poligono:
            for s_nome, s_lat, s_lng, _ in sorted(sedes_por_poligono[poly_idx], key=lambda x: -x[3]):
                adicionar_capital_unica(caps_gn, transliterar_para_portugues(s_nome), s_lat, s_lng)
        if not caps_gn and (pais_iso, adm1) in sedes_por_codigo_adm1:
            for s_nome, s_lat, s_lng, _ in sorted(sedes_por_codigo_adm1[(pais_iso, adm1)], key=lambda x: -x[3]):
                adicionar_capital_unica(caps_gn, transliterar_para_portugues(s_nome), s_lat, s_lng)

        if poly_idx is not None:
            lat, lng = ajustar_ponto_no_poligono(lat, lng, poly_idx, geometrias, metadados_poly, caps_gn)
            poligonos_trancados.add(poly_idx)

        adm1_vistos_norm.add((pais_iso, nm_norm))
        adm1_coords_por_nome[(pais_iso, nm_norm)].append((lat, lng))
        if adm1:
            adm1_pai_valido.add((pais_iso, adm1))
        cap_principal = caps_gn[0] if caps_gn else {}

        registros_adm1_validados.append({
            "osm_id": f"gn_{gid}",
            "iso": pais_iso,
            "iso_3166_2": "",
            "nome": nome_pt_final,
            "nome_local": nome_limpo_en,
            "lat": lat,
            "lng": lng,
            "wikidata": "",
            "capitais": caps_gn,
            "cap_nome": cap_principal.get("nome", ""),
            "cap_lat": cap_principal.get("lat"),
            "cap_lng": cap_principal.get("lng"),
            "poly_idx": poly_idx,
        })

        features.append({
            "type": "Feature",
            "properties": {
                "id": gid,
                "nome": nome_pt_final.upper(),
                "pais": pais_iso,
                "nivel": 1,
                "pop": pop,
            },
            "geometry": {"type": "Point", "coordinates": [lng, lat]},
        })

    # 4. Nível 2: Exige PAI ADM1 VALIDADO + Trava por Chave Hierárquica (pais, adm1, adm2)
    subdivisoes_n2 = []
    pares_sub_traduzir = []

    for gid, nome, nome_ascii, lat, lng, fcode, pais_iso, adm1, adm2, adm3, pop in entidades_admin:
        if fcode not in ("ADM2", "ADM3") or pais_iso not in vistas_pais:
            continue

        # Regra rígida de descendência: só entra se o PAI ADM1 estiver validado
        if adm1 and (pais_iso, adm1) not in adm1_pai_valido:
            continue

        c = contagem_admin[pais_iso]
        modo = estrutura_pais.get(pais_iso, "APENAS_ADM1")
        eh_territorio_especial = (c["PCLS"] + c["PCLD"] + c["TERR"]) > 0 and (c["PCLI"] + c["PCLIX"]) == 0
        eh_micro_entidade = eh_territorio_especial or (c["ADM2"] == 0 and pop_pais[pais_iso] < 250000)
        if eh_micro_entidade:
            continue

        nm_norm = normalizar_nome(nome_ascii or nome)
        if not nm_norm:
            continue

        if fcode == "ADM2" and modo == "USA_ADM2":
            chave_n2 = (pais_iso, adm1, adm2, "")
            if chave_n2 in chaves_subdivisoes_trancadas:
                continue
            if any(
                distancia_km(lat, lng, alat, alng) < 35.0
                for alat, alng in adm1_coords_por_nome.get((pais_iso, nm_norm), [])
            ):
                continue
            chaves_subdivisoes_trancadas.add(chave_n2)
            if adm1 and adm2:
                adm2_pai_valido.add((pais_iso, adm1, adm2))
            nome_limpo = limpar_prefixo_exibicao(nome_ascii or nome)
            if re.search(r"\b(North|South|East|West|Central|Northern|Southern|Eastern|Western|Upper|Lower|Greater|New|Old|Saint|Island|Coast|Valley|Mountain|Lake|River)\b", nome_limpo, re.I):
                pares_sub_traduzir.append((pais_iso, nome_limpo))
            subdivisoes_n2.append((gid, nome, nome_ascii, lat, lng, pais_iso, chave_n2, pop, nome_limpo))

        elif fcode == "ADM3" and modo == "PULA_ADM2_USA_ADM3":
            if pop > 0 and pop < 5000:
                continue
            chave_n2 = (pais_iso, adm1, adm2, adm3)
            if chave_n2 in chaves_subdivisoes_trancadas:
                continue
            if any(
                distancia_km(lat, lng, alat, alng) < 35.0
                for alat, alng in adm1_coords_por_nome.get((pais_iso, nm_norm), [])
            ):
                continue
            chaves_subdivisoes_trancadas.add(chave_n2)
            if adm1 and adm2:
                adm2_pai_valido.add((pais_iso, adm1, adm2))
            nome_limpo = limpar_prefixo_exibicao(nome_ascii or nome)
            subdivisoes_n2.append((gid, nome, nome_ascii, lat, lng, pais_iso, chave_n2, pop, nome_limpo))

    # 5. Nível 3: Exige PAI ADM2 VALIDADO + Trava por Chave Hierárquica (pais, adm1, adm2, adm3)
    subdivisoes_n3 = []
    for gid, nome, nome_ascii, lat, lng, fcode, pais_iso, adm1, adm2, adm3, pop in entidades_admin:
        if fcode != "ADM3" or pais_iso not in vistas_pais:
            continue
        c = contagem_admin[pais_iso]
        modo = estrutura_pais.get(pais_iso, "APENAS_ADM1")
        if not (modo == "USA_ADM2" and c["ADM3"] <= 1500 and contagem_sedes[pais_iso]["PPLA3"] >= 10):
            continue

        # Regra rígida de descendência: só entra se o PAI ADM2 existir e estiver validado
        if adm1 and adm2 and (pais_iso, adm1, adm2) not in adm2_pai_valido:
            continue

        chave_n3 = (pais_iso, adm1, adm2, adm3)
        if chave_n3 in chaves_subdivisoes_trancadas:
            continue
        chaves_subdivisoes_trancadas.add(chave_n3)
        nome_limpo = limpar_prefixo_exibicao(nome_ascii or nome)
        subdivisoes_n3.append((gid, nome, nome_ascii, lat, lng, pais_iso, chave_n3, pop, nome_limpo))

    traducoes_sub_pt = traduzir_lote_wikidata_pt(pares_sub_traduzir) if pares_sub_traduzir else {}

    for nivel_sub, lista_subs, raio_ac, passo_g in (
        (2, subdivisoes_n2, 10.0, 0.06),
        (3, subdivisoes_n3, 5.0, 0.035),
    ):
        for gid, nome, nome_ascii, lat, lng, pais_iso, chave_hier, pop, nome_limpo in lista_subs:
            sedes_prox = sedes_locais_por_chave.get(chave_hier, [])
            lat, lng = ajustar_ponto_subdivisao_local(
                lat, lng, geometrias, arvore_poly, sedes_prox, raio_anti_colisao_km=raio_ac, passo_graus=passo_g
            )
            nome_sub_pt = escolher_melhor_nome_pt(
                wd_pt=traducoes_sub_pt.get((pais_iso, nome_limpo), ""),
                geonames_nome=nome_limpo,
            )
            features.append({
                "type": "Feature",
                "properties": {
                    "id": gid,
                    "nome": nome_sub_pt.upper(),
                    "pais": pais_iso,
                    "nivel": nivel_sub,
                    "pop": pop,
                },
                "geometry": {"type": "Point", "coordinates": [lng, lat]},
            })

    # Exporta também as chaves hierárquicas validadas no cache para sincronização rígida com atualizar_capitais.py
    pacote_cache = {
        "adm1_validados": registros_adm1_validados,
        "paises_validos": sorted(vistas_pais),
        "adm1_pais_validos": [list(k) for k in sorted(adm1_pai_valido)],
        "adm2_pais_validos": [list(k) for k in sorted(adm2_pai_valido)],
    }
    with open(ARQUIVO_CACHE_TRIANGULACAO, "w", encoding="utf-8") as f_cache:
        json.dump(pacote_cache, f_cache, ensure_ascii=False)

    print(
        f"Total final rígido: {len(poligonos_trancados)} polígonos ADM1 trancados | "
        f"{len(adm1_pai_valido)} pais ADM1 | {len(adm2_pai_valido)} pais ADM2."
    )

    features.sort(key=lambda x: (x["properties"]["nivel"], -x["properties"]["pop"]))
    for feat in features:
        del feat["properties"]["pop"]

    geojson = {"type": "FeatureCollection", "features": features}

    with open(ARQUIVO_SAIDA, "w", encoding="utf-8") as out:
        json.dump(geojson, out, ensure_ascii=False, separators=(",", ":"))

    print(f"Concluído: {len(features)} rótulos salvos em {ARQUIVO_SAIDA}.")


if __name__ == "__main__":
    gerar_geojson()