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

from shapely.geometry import Point, shape
from shapely.strtree import STRtree

socket.setdefaulttimeout(30)

URL_GEONAMES = "https://download.geonames.org/export/dump/allCountries.zip"
URL_WIKIDATA_SPARQL = "https://query.wikidata.org/sparql"
URL_GB_ADM0 = "https://github.com/wmgeolab/geoBoundaries/raw/main/releaseData/CGAZ/geoBoundariesCGAZ_ADM0.geojson"
URL_GB_ADM1 = "https://github.com/wmgeolab/geoBoundaries/raw/main/releaseData/CGAZ/geoBoundariesCGAZ_ADM1.geojson"
URL_GB_ADM2 = "https://github.com/wmgeolab/geoBoundaries/raw/main/releaseData/CGAZ/geoBoundariesCGAZ_ADM2.geojson"

OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]

ARQUIVO_SAIDA = "rotulos_admin.geojson"
ARQUIVO_CACHE_CASCATA = "_cascata_fronteiras.json"

# Substituições de nomes administrativos históricos ou obsoletos por designação atualizada
NOMES_ATUALIZADOS_NORM = {
    "caprivi": "Zambeze",
    "caprivizipfel": "Zambeze",
}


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
    chave = normalizar_nome(limpo or texto)
    if chave in NOMES_ATUALIZADOS_NORM:
        return NOMES_ATUALIZADOS_NORM[chave]
    return limpo or texto


def transliterar_para_portugues(texto):
    if not texto:
        return ""
    t = limpar_prefixo_exibicao(texto)
    substituicoes = [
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
        (r"\bAnd\b", "e"),
        (r"\bOf\b", "de"),
        (r"\bThe\b", ""),
    ]
    for padrao, sub in substituicoes:
        t = re.sub(padrao, sub, t, flags=re.IGNORECASE)

    if any(ord(ch) > 591 for ch in t):
        t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode("ascii")

    t = re.sub(r"([aeiou])sh\b", r"\1xe", t, flags=re.IGNORECASE)
    t = re.sub(r"\bSh", "Ch", t)
    t = re.sub(r"\bsh", "ch", t)
    t = re.sub(r"kh", "c", t, flags=re.IGNORECASE)
    t = re.sub(r"\s{2,}", " ", t)
    return limpar_prefixo_exibicao(t.strip() or texto)


def escolher_melhor_nome_pt(wiki_pt="", wd_pt="", osm_pt="", osm_local="", geonames_nome=""):
    for cand in (wiki_pt, wd_pt, osm_pt):
        if cand and not cand.startswith("Q"):
            limpo = limpar_prefixo_exibicao(cand)
            if limpo:
                return limpo
    for bruto in (osm_local, geonames_nome):
        if bruto:
            trad = transliterar_para_portugues(bruto)
            if trad:
                return trad
    return ""


def distancia_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def baixar_json(url, timeout=180):
    for tentativa in range(1, 4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "AtlasMundialSeculoXXI/16.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            print(f"Retentativa {tentativa}/3 download ({url.rsplit('/', 1)[-1]}): {e}", flush=True)
            time.sleep(3 * tentativa)
    raise RuntimeError(f"Falha ao baixar {url} após 3 tentativas.")


def carregar_geoboundaries_nivel(url, nivel_label):
    print(f"Baixando polígonos reais de {nivel_label} (geoBoundaries CGAZ)...", flush=True)
    dados = baixar_json(url, timeout=180)
    registros = []
    for idx, feat in enumerate(dados.get("features", [])):
        props = feat.get("properties", {})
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
                maior = max(geom.geoms, key=lambda g: g.area)
                pt_int = maior.representative_point()
            else:
                pt_int = geom.representative_point()

            iso3 = (props.get("shapeGroup") or props.get("ISO_A3") or "").upper()
            nome_gb = props.get("shapeName") or props.get("NAME") or ""
            shape_id = props.get("shapeID") or f"gb_{nivel_label}_{idx}"

            registros.append({
                "shape_id": shape_id,
                "iso3": iso3,
                "nome_gb": nome_gb,
                "geom": geom,
                "area": float(geom.area),
                "lat_int": round(float(pt_int.y), 4),
                "lng_int": round(float(pt_int.x), 4),
            })
        except Exception:
            continue
    print(f"{nivel_label}: {len(registros)} polígonos reais carregados.", flush=True)
    return registros


def garantir_terra_firme_costeira(lat, lng, geometrias, metadados, arvore):
    pt = Point(lng, lat)
    for idx in arvore.query(pt):
        if geometrias[int(idx)].contains(pt):
            return round(float(lat), 4), round(float(lng), 4)

    buffer_pt = pt.buffer(0.25)
    melhor_idx = None
    menor_dist = 999.0
    for idx in arvore.query(buffer_pt):
        d = geometrias[int(idx)].distance(pt)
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


def eh_cidade_ou_municipio_osm(tags):
    place = (tags.get("place") or "").lower()
    if place in ("municipality", "city", "town", "village", "suburb", "borough", "hamlet", "locality", "quarter"):
        return True

    border_type = (tags.get("border_type") or "").lower()
    if any(k in border_type for k in (
        "municip", "commune", "city", "town", "village", "parish", "ward",
        "barrio", "gemeinde", "comune", "concelho", "freguesia", "borough"
    )):
        return True

    admin_type = (
        tags.get("name:prefix")
        or tags.get("admin_type:FR")
        or tags.get("admin_type:ES")
        or tags.get("admin_type:PT")
        or ""
    ).lower()
    if any(k in admin_type for k in (
        "commune", "municipio", "município", "municipality", "gemeinde",
        "comune", "cidade", "city", "town", "village"
    )):
        return True

    return False


def coletar_metadados_rapidos_osm():
    print("Coletando estrutura administrativa no OpenStreetMap...", flush=True)
    rels_por_id = {}
    nos_total = {}

    blocos_geograficos = [
        ("Américas", "-90,-180,90,-30"),
        ("Europa", "34,-30,75,60"),
        ("África", "-40,-25,38,60"),
        ("Ásia Oeste/Sul", "-15,25,55,105"),
        ("Ásia Leste/Oceania", "-55,100,82,180"),
    ]

    for idx_b, (nome_bloco, bbox) in enumerate(blocos_geograficos):
        for etapa, filtro_lvl in [("N4", "4"), ("N5-7", "5|6|7")]:
            query = f"""
            [out:json][timeout:18];
            relation["boundary"="administrative"]["admin_level"~"^({filtro_lvl})$"]({bbox})->.rels;
            .rels out tags center;
            (
              node(r.rels:"admin_centre");
              node(r.rels:"capital");
            );
            out tags center;
            """
            payload = urllib.parse.urlencode({"data": query}).encode("utf-8")
            sucesso = False
            for tentativa in range(1, 3):
                endpoint = OVERPASS_ENDPOINTS[(idx_b + tentativa - 1) % len(OVERPASS_ENDPOINTS)]
                try:
                    req = urllib.request.Request(
                        endpoint,
                        data=payload,
                        headers={"User-Agent": "AtlasMundialSeculoXXI/16.0"},
                    )
                    with urllib.request.urlopen(req, timeout=22) as resp:
                        texto = resp.read().decode("utf-8").strip()
                        if not texto.startswith("{"):
                            raise ValueError("Resposta não-JSON")
                        dados = json.loads(texto)
                    rels = [e for e in dados.get("elements", []) if e.get("type") == "relation"]
                    nos = {e["id"]: e for e in dados.get("elements", []) if e.get("type") == "node" and "lat" in e}
                    for r in rels:
                        rels_por_id[r["id"]] = r
                    nos_total.update(nos)
                    print(f"OSM [{nome_bloco} - {etapa}]: {len(rels)} relações.", flush=True)
                    sucesso = True
                    break
                except Exception:
                    time.sleep(1.5)
            if not sucesso:
                print(f"Aviso: OSM [{nome_bloco} - {etapa}] ignorado por lentidão do servidor.", flush=True)

    rels_total = list(rels_por_id.values())
    print(f"Total OSM consolidado: {len(rels_total)} relações únicas e {len(nos_total)} sedes.", flush=True)
    return rels_total, nos_total


def baixar_paises_e_capitais_wikidata():
    print("Consultando países, territórios e capitais no Wikidata...", flush=True)
    iso3_para_iso2 = {}
    nomes_pt = {}
    capitais_nacionais = []

    query = """
    SELECT DISTINCT ?iso2 ?iso3 ?countryLabel ?wikiPtTitle ?capLabel ?capWikiPt ?capCoord WHERE {
      ?country wdt:P297 ?iso2 .
      OPTIONAL { ?country wdt:P298 ?iso3 . }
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
            "User-Agent": "AtlasMundialSeculoXXI/16.0",
            "Accept": "application/sparql-results+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            dados = json.loads(resp.read().decode("utf-8"))
        for b in dados.get("results", {}).get("bindings", []):
            iso2 = b.get("iso2", {}).get("value", "").upper()
            iso3 = b.get("iso3", {}).get("value", "").upper()
            if iso2 and iso3:
                iso3_para_iso2[iso3] = iso2
            lbl = b.get("countryLabel", {}).get("value", "")
            wiki_pt = re.sub(r"\s*\([^)]*\)", "", b.get("wikiPtTitle", {}).get("value", "")).strip()
            escolhido = escolher_melhor_nome_pt(wiki_pt=wiki_pt, wd_pt=lbl)
            if iso2 and escolhido and iso2 not in nomes_pt:
                nomes_pt[iso2] = escolhido

            cap_lbl = b.get("capLabel", {}).get("value", "")
            cap_wiki_pt = re.sub(r"\s*\([^)]*\)", "", b.get("capWikiPt", {}).get("value", "")).strip()
            cap_coord = b.get("capCoord", {}).get("value", "")
            m = re.match(r"Point\(([-\d.]+)\s+([-\d.]+)\)", cap_coord)
            melhor_cap = cap_wiki_pt or (cap_lbl if (cap_lbl and not cap_lbl.startswith("Q")) else "")
            if iso2 and melhor_cap and m:
                capitais_nacionais.append({
                    "iso": iso2,
                    "nome": melhor_cap,
                    "lng": round(float(m.group(1)), 4),
                    "lat": round(float(m.group(2)), 4),
                })
    except Exception as e:
        print(f"Aviso Wikidata países: {e}", flush=True)
    return iso3_para_iso2, nomes_pt, capitais_nacionais


def enriquecer_qids_wikidata(qids):
    wd_info = {}
    lista = sorted(set(qids))
    if not lista:
        return wd_info
    lote_tam = 300
    print(f"Validando {len(lista)} entidades no Wikidata/Wikipédia PT...", flush=True)
    for i in range(0, len(lista), lote_tam):
        lote = lista[i : i + lote_tam]
        vals = " ".join(f"wd:{q}" for q in lote)
        query = f"""
        SELECT DISTINCT ?item ?itemLabel ?wikiPtTitle ?capLabel ?capWikiPt ?capCoord ?ehCidade WHERE {{
          VALUES ?item {{ {vals} }}
          BIND(EXISTS {{
            ?item wdt:P31/wdt:P279* ?tipoCidade .
            VALUES ?tipoCidade {{ wd:Q515 wd:Q15284 wd:Q484170 wd:Q3957 wd:Q532 }}
          }} AS ?ehCidade)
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
          SERVICE wikibase:label {{ bd:serviceParam wikibase:language "pt,pt-br,en,es,fr". }}
        }}
        """
        url = URL_WIKIDATA_SPARQL + "?format=json&query=" + urllib.parse.quote(query)
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "AtlasMundialSeculoXXI/16.0",
                "Accept": "application/sparql-results+json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=35) as resp:
                dados = json.loads(resp.read().decode("utf-8"))
            for b in dados.get("results", {}).get("bindings", []):
                qid = b.get("item", {}).get("value", "").rsplit("/", 1)[-1]
                lbl = b.get("itemLabel", {}).get("value", "")
                wiki_pt = re.sub(r"\s*\([^)]*\)", "", b.get("wikiPtTitle", {}).get("value", "")).strip()
                eh_cidade = b.get("ehCidade", {}).get("value", "false") == "true"
                cap_lbl = b.get("capLabel", {}).get("value", "")
                cap_wiki_pt = re.sub(r"\s*\([^)]*\)", "", b.get("capWikiPt", {}).get("value", "")).strip()
                cap_coord = b.get("capCoord", {}).get("value", "")
                m = re.match(r"Point\(([-\d.]+)\s+([-\d.]+)\)", cap_coord)
                if qid:
                    item = wd_info.setdefault(qid, {"wiki_pt": "", "wd_pt": "", "eh_cidade": False, "capitais": []})
                    if eh_cidade:
                        item["eh_cidade"] = True
                    if wiki_pt and not item["wiki_pt"]:
                        item["wiki_pt"] = wiki_pt
                    if lbl and not lbl.startswith("Q") and not item["wd_pt"]:
                        item["wd_pt"] = lbl
                    if m and (cap_wiki_pt or (cap_lbl and not cap_lbl.startswith("Q"))):
                        melhor_cap = cap_wiki_pt or cap_lbl
                        if not any(normalizar_nome(c["nome"]) == normalizar_nome(melhor_cap) for c in item["capitais"]):
                            item["capitais"].append({
                                "nome": melhor_cap,
                                "lng": round(float(m.group(1)), 4),
                                "lat": round(float(m.group(2)), 4),
                            })
        except Exception:
            pass
    return wd_info


def processar_geonames():
    print("Baixando base complementar do GeoNames (allCountries)...", flush=True)
    req = urllib.request.Request(URL_GEONAMES, headers={"User-Agent": "AtlasMundialSeculoXXI/16.0"})
    with urllib.request.urlopen(req, timeout=180) as resp:
        dados_zip = resp.read()

    contagem_gn = defaultdict(lambda: defaultdict(int))
    sedes_por_pais_fcode = defaultdict(list)
    sedes_nacionais = []
    cidades_por_pais = defaultdict(list)
    adm_gn_por_pais_nivel = defaultdict(lambda: defaultdict(list))

    with zipfile.ZipFile(io.BytesIO(dados_zip)) as zf:
        with zf.open("allCountries.txt") as f:
            for linha_b in f:
                cols = linha_b.decode("utf-8").rstrip("\r\n").split("\t")
                if len(cols) < 15:
                    continue
                fclass, fcode, iso = cols[6], cols[7], cols[8]
                if not iso:
                    continue

                if fclass == "P":
                    pop_p = int(cols[14] or 0)
                    lat_p = round(float(cols[4]), 4)
                    lng_p = round(float(cols[5]), 4)
                    if pop_p >= 15000 or fcode in ("PPLC", "PPLA", "PPLA2", "PPLA3"):
                        cidades_por_pais[iso].append({
                            "nome_norm": normalizar_nome(cols[1]),
                            "ascii_norm": normalizar_nome(cols[2]),
                            "lat": lat_p,
                            "lng": lng_p,
                        })
                    if fcode in ("PPLC", "PPLA", "PPLA2", "PPLA3"):
                        contagem_gn[iso][fcode] += 1
                        obj = {
                            "id": cols[0],
                            "nome": cols[1],
                            "nome_ascii": cols[2],
                            "lat": lat_p,
                            "lng": lng_p,
                            "fcode": fcode,
                            "adm1": cols[10],
                            "adm2": cols[11],
                            "adm3": cols[12],
                            "pop": pop_p,
                        }
                        if fcode == "PPLC":
                            sedes_nacionais.append(obj | {"pais": iso})
                        sedes_por_pais_fcode[(iso, fcode)].append(obj)

                elif fclass == "A" and fcode in ("PCLI", "PCLIX", "PCLS", "PCLD", "TERR", "ADM1", "ADM2", "ADM3", "ADM4"):
                    contagem_gn[iso][fcode] += 1
                    if fcode.startswith("ADM"):
                        lvl_n = int(fcode[-1])
                        adm_gn_por_pais_nivel[iso][lvl_n].append({
                            "id": cols[0],
                            "nome": cols[1],
                            "nome_ascii": cols[2],
                            "lat": round(float(cols[4]), 4),
                            "lng": round(float(cols[5]), 4),
                            "adm1": cols[10],
                            "adm2": cols[11],
                            "adm3": cols[12],
                            "pop": int(cols[14] or 0),
                        })

    return (
        contagem_gn,
        sedes_por_pais_fcode,
        sedes_nacionais,
        cidades_por_pais,
        adm_gn_por_pais_nivel,
    )


def regiao_coincide_com_cidade(nome_regiao, lat_reg, lng_reg, area_graus, iso2, cidades_por_pais, sedes_candidatas):
    if area_graus is not None and area_graus < 0.008:
        return True

    nn_reg = normalizar_nome(nome_regiao)
    if not nn_reg:
        return True

    if area_graus is not None and area_graus >= 0.12:
        return False

    for sed in sedes_candidatas:
        if normalizar_nome(sed["nome"]) == nn_reg:
            if distancia_km(lat_reg, lng_reg, sed["lat"], sed["lng"]) < 8.0 and (area_graus is None or area_graus < 0.04):
                return True

    for cid in cidades_por_pais.get(iso2, []):
        if nn_reg in (cid["nome_norm"], cid["ascii_norm"]):
            if distancia_km(lat_reg, lng_reg, cid["lat"], cid["lng"]) < 6.0 and (area_graus is None or area_graus < 0.03):
                return True

    return False


def construir_cadeia_real_por_pais(
    todos_n0,
    paises_geom_por_iso,
    gb_adm1_por_pais,
    gb_adm2_por_pais,
    osm_por_pais_camada,
    adm_gn_por_pais_nivel,
    cidades_por_pais,
    sedes_por_pais_fcode,
):
    """
    A partir de cada país/território (Nível 0), monta as subdivisões reais
    em cascata de cima para baixo:
      - subdivisão imediata abaixo do Nível 0 -> Nível 1
      - subdivisão imediata abaixo do Nível 1 -> Nível 2
      - subdivisão imediata abaixo do Nível 2 -> Nível 3
    Descarta qualquer nível que coincida com cidade ou passe do Nível 3.
    """
    cadeia_por_pais = {}

    for iso2 in sorted(todos_n0):
        if iso2 not in paises_geom_por_iso:
            continue

        camadas_brutas = []

        itens_adm1 = []
        for reg in gb_adm1_por_pais.get(iso2, []):
            if regiao_coincide_com_cidade(
                reg["nome_pt"], reg["lat_int"], reg["lng_int"], reg["area"], iso2, cidades_por_pais, reg["capitais"]
            ):
                continue
            itens_adm1.append(reg)
        if itens_adm1:
            camadas_brutas.append(("GB_ADM1", itens_adm1))

        for lvl_osm in sorted(osm_por_pais_camada.get(iso2, {}).keys()):
            rels_lvl = osm_por_pais_camada[iso2][lvl_osm]
            if len(rels_lvl) < 1:
                continue
            if any(abs(len(rels_lvl) - len(c[1])) <= max(1, int(len(c[1]) * 0.12)) for c in camadas_brutas):
                continue
            if camadas_brutas and len(rels_lvl) < len(camadas_brutas[-1][1]):
                continue
            if camadas_brutas and len(rels_lvl) > len(camadas_brutas[-1][1]) * 15:
                continue
            camadas_brutas.append((f"OSM_{lvl_osm}", rels_lvl))

        itens_adm2 = []
        for reg in gb_adm2_por_pais.get(iso2, []):
            if regiao_coincide_com_cidade(
                reg["nome_pt"], reg["lat_int"], reg["lng_int"], reg["area"], iso2, cidades_por_pais, reg["capitais"]
            ):
                continue
            itens_adm2.append(reg)
        if itens_adm2:
            if not camadas_brutas or len(itens_adm2) > len(camadas_brutas[-1][1]):
                camadas_brutas.append(("GB_ADM2", itens_adm2))

        if len(camadas_brutas) < 3 and adm_gn_por_pais_nivel.get(iso2, {}).get(3):
            itens_gn3 = []
            sedes_p3 = sedes_por_pais_fcode.get((iso2, "PPLA3"), [])
            sedes_p3_por_codigo = {(s["adm1"], s["adm2"], s["adm3"]): s for s in sedes_p3 if s["adm3"]}

            for g3 in adm_gn_por_pais_nivel[iso2][3]:
                nome3 = transliterar_para_portugues(g3["nome_ascii"] or g3["nome"])
                caps3 = []
                s_match = sedes_p3_por_codigo.get((g3["adm1"], g3["adm2"], g3["adm3"]))
                if s_match:
                    caps3.append({
                        "nome": transliterar_para_portugues(s_match["nome"]),
                        "lat": s_match["lat"],
                        "lng": s_match["lng"],
                    })
                if not caps3:
                    proximas = [
                        s3 for s3 in sedes_p3
                        if distancia_km(g3["lat"], g3["lng"], s3["lat"], s3["lng"]) <= 35.0
                    ]
                    if proximas:
                        s_top = sorted(proximas, key=lambda x: -x["pop"])[0]
                        caps3.append({
                            "nome": transliterar_para_portugues(s_top["nome"]),
                            "lat": s_top["lat"],
                            "lng": s_top["lng"],
                        })
                if regiao_coincide_com_cidade(nome3, g3["lat"], g3["lng"], None, iso2, cidades_por_pais, caps3):
                    continue
                itens_gn3.append({
                    "shape_id": f"gn3_{g3['id']}",
                    "nome_pt": nome3,
                    "geom": None,
                    "area": None,
                    "lat_int": g3["lat"],
                    "lng_int": g3["lng"],
                    "capitais": caps3,
                })
            if itens_gn3 and (not camadas_brutas or len(itens_gn3) > len(camadas_brutas[-1][1])):
                camadas_brutas.append(("GN_ADM3", itens_gn3))

        camadas_brutas.sort(key=lambda item: len(item[1]))
        # Limita estritamente aos 3 primeiros níveis reais abaixo do país/território (Nível 1, 2 e 3)
        cadeia_por_pais[iso2] = camadas_brutas[:3]

    return cadeia_por_pais


def gerar_geojson():
    t0 = time.time()
    iso3_para_iso2, nomes_paises_pt, capitais_nacionais_wd = baixar_paises_e_capitais_wikidata()
    (
        contagem_gn,
        sedes_por_pais_fcode,
        sedes_nacionais_gn,
        cidades_por_pais,
        adm_gn_por_pais_nivel,
    ) = processar_geonames()

    gb_adm0 = carregar_geoboundaries_nivel(URL_GB_ADM0, "ADM0 (Países e Territórios)")
    gb_adm1 = carregar_geoboundaries_nivel(URL_GB_ADM1, "ADM1")
    gb_adm2 = carregar_geoboundaries_nivel(URL_GB_ADM2, "ADM2")

    geometrias_costa = [r["geom"] for r in gb_adm0]
    metadados_costa = [{"lat_interna": r["lat_int"], "lng_interna": r["lng_int"]} for r in gb_adm0]
    arvore_costa = STRtree(geometrias_costa)

    rels_osm, nos_osm = coletar_metadados_rapidos_osm()
    qids = [
        el.get("tags", {}).get("wikidata", "").strip()
        for el in rels_osm
        if re.match(r"^Q\d+$", el.get("tags", {}).get("wikidata", "").strip())
    ]
    wd_info = enriquecer_qids_wikidata(qids)

    osm_por_pais_nome = defaultdict(list)
    osm_por_pais_camada = defaultdict(lambda: defaultdict(list))

    for el in rels_osm:
        tags = el.get("tags", {})
        if eh_cidade_ou_municipio_osm(tags):
            continue

        try:
            lvl = int(tags.get("admin_level", "0"))
        except ValueError:
            continue
        if lvl not in (4, 5, 6, 7):
            continue

        iso3166_2 = tags.get("ISO3166-2", "").upper()
        iso2 = (tags.get("ISO3166-1:alpha2") or iso3166_2[:2]).upper()
        if not re.match(r"^[A-Z]{2}$", iso2):
            continue

        wd_qid = tags.get("wikidata", "").strip()
        info_wd = wd_info.get(wd_qid, {})
        if info_wd.get("eh_cidade"):
            continue

        nome_pt = escolher_melhor_nome_pt(
            wiki_pt=info_wd.get("wiki_pt", ""),
            wd_pt=info_wd.get("wd_pt", ""),
            osm_pt=tags.get("name:pt", ""),
            osm_local=tags.get("name") or tags.get("int_name") or "",
        )
        if not nome_pt:
            continue

        caps = []
        for m in el.get("members", []):
            if m.get("type") == "node" and m.get("role") in ("admin_centre", "capital"):
                no = nos_osm.get(m.get("ref"))
                if no:
                    nt = no.get("tags", {})
                    cn = escolher_melhor_nome_pt(osm_pt=nt.get("name:pt", ""), osm_local=nt.get("name") or "")
                    if cn:
                        caps.append({"nome": cn, "lat": round(float(no["lat"]), 4), "lng": round(float(no["lon"]), 4)})
        if not caps:
            caps.extend(info_wd.get("capitais", []))

        center = el.get("center", {})
        lat_c = round(float(center.get("lat", 0.0)), 4)
        lng_c = round(float(center.get("lon", 0.0)), 4)

        item_osm = {
            "shape_id": f"osm_{el['id']}",
            "iso": iso2,
            "admin_level": lvl,
            "nome_pt": nome_pt,
            "geom": None,
            "area": None,
            "lat_int": lat_c,
            "lng_int": lng_c,
            "capitais": caps,
        }
        osm_por_pais_camada[iso2][lvl].append(item_osm)
        for cand_nm in (nome_pt, tags.get("name", ""), tags.get("int_name", "")):
            nn = normalizar_nome(cand_nm)
            if nn:
                osm_por_pais_nome[(iso2, nn)].append(item_osm)

    sedes_n1_lista = []
    for (iso_k, fc_k), lista_s in sedes_por_pais_fcode.items():
        if fc_k in ("PPLA", "PPLC"):
            for s in lista_s:
                sedes_n1_lista.append((iso_k, s, Point(s["lng"], s["lat"])))
    arvore_sedes_n1 = STRtree([x[2] for x in sedes_n1_lista]) if sedes_n1_lista else None

    sedes_n2_lista = []
    for (iso_k, fc_k), lista_s in sedes_por_pais_fcode.items():
        if fc_k == "PPLA2":
            for s in lista_s:
                sedes_n2_lista.append((iso_k, s, Point(s["lng"], s["lat"])))
    arvore_sedes_n2 = STRtree([x[2] for x in sedes_n2_lista]) if sedes_n2_lista else None

    print("Vinculando nomes atualizados e capitais às subdivisões...", flush=True)
    gb_adm1_por_pais = defaultdict(list)
    for reg in gb_adm1:
        iso2 = iso3_para_iso2.get(reg["iso3"], reg["iso3"][:2])
        if not iso2:
            continue
        nn = normalizar_nome(reg["nome_gb"])
        match_osm = next(iter(osm_por_pais_nome.get((iso2, nn), [])), None)
        nome_pt = match_osm["nome_pt"] if match_osm else transliterar_para_portugues(reg["nome_gb"])
        caps = list(match_osm["capitais"]) if match_osm else []
        if not caps and arvore_sedes_n1 is not None:
            dentro = []
            for idx_s in arvore_sedes_n1.query(reg["geom"]):
                iso_s, s_obj, pt_s = sedes_n1_lista[int(idx_s)]
                if iso_s == iso2 and reg["geom"].contains(pt_s):
                    dentro.append(s_obj)
            if dentro:
                top = sorted(dentro, key=lambda x: (0 if x["fcode"] == "PPLA" else 1, -x["pop"]))[0]
                caps.append({"nome": transliterar_para_portugues(top["nome"]), "lat": top["lat"], "lng": top["lng"]})
        gb_adm1_por_pais[iso2].append(reg | {"nome_pt": nome_pt, "capitais": caps})

    gb_adm2_por_pais = defaultdict(list)
    for reg in gb_adm2:
        iso2 = iso3_para_iso2.get(reg["iso3"], reg["iso3"][:2])
        if not iso2:
            continue
        nn = normalizar_nome(reg["nome_gb"])
        match_osm = next(iter(osm_por_pais_nome.get((iso2, nn), [])), None)
        nome_pt = match_osm["nome_pt"] if match_osm else transliterar_para_portugues(reg["nome_gb"])
        caps = list(match_osm["capitais"]) if match_osm else []
        if not caps and arvore_sedes_n2 is not None:
            dentro = []
            for idx_s in arvore_sedes_n2.query(reg["geom"]):
                iso_s, s_obj, pt_s = sedes_n2_lista[int(idx_s)]
                if iso_s == iso2 and reg["geom"].contains(pt_s):
                    dentro.append(s_obj)
            if dentro:
                top = sorted(dentro, key=lambda x: -x["pop"])[0]
                caps.append({"nome": transliterar_para_portugues(top["nome"]), "lat": top["lat"], "lng": top["lng"]})
        gb_adm2_por_pais[iso2].append(reg | {"nome_pt": nome_pt, "capitais": caps})

    features = []
    capitais_para_exportar = []
    paises_geom_por_iso = {}
    todos_n0 = set()

    # 1. NÍVEL 0: Todos os países do mundo e territórios (nivel = 0)
    for reg in gb_adm0:
        iso3 = reg["iso3"]
        iso2 = iso3_para_iso2.get(iso3, iso3[:2])
        if not iso2 or iso2 in todos_n0:
            continue

        nome_exib = nomes_paises_pt.get(iso2) or transliterar_para_portugues(reg["nome_gb"])
        lat_t, lng_t = garantir_terra_firme_costeira(reg["lat_int"], reg["lng_int"], geometrias_costa, metadados_costa, arvore_costa)

        todos_n0.add(iso2)
        paises_geom_por_iso[iso2] = reg["geom"]

        features.append({
            "type": "Feature",
            "properties": {
                "id": reg["shape_id"],
                "nome": nome_exib.upper(),
                "pais": iso2,
                "nivel": 0,
            },
            "geometry": {"type": "Point", "coordinates": [lng_t, lat_t]},
        })

    # 2. Cadeia de níveis reais abaixo do Nível 0 (Nível 1 -> Nível 2 -> Nível 3)
    cadeia_por_pais = construir_cadeia_real_por_pais(
        todos_n0,
        paises_geom_por_iso,
        gb_adm1_por_pais,
        gb_adm2_por_pais,
        osm_por_pais_camada,
        adm_gn_por_pais_nivel,
        cidades_por_pais,
        sedes_por_pais_fcode,
    )

    print("Validando cascata espacial (Nível 0 -> 1 -> 2 -> 3) com rótulo e capital...", flush=True)
    for iso2 in sorted(todos_n0):
        poly_pais = paises_geom_por_iso[iso2]
        camadas = cadeia_por_pais.get(iso2, [])
        polys_nivel_anterior = [poly_pais]
        arvore_anterior = STRtree(polys_nivel_anterior)

        for idx_camada, (origem_camada, itens_camada) in enumerate(camadas):
            nivel_real = idx_camada + 1
            if nivel_real > 3:
                break

            vistos_no_nivel = set()
            polys_nivel_atual = []

            for reg in itens_camada:
                nome_pt = reg["nome_pt"]
                chave_dup = (normalizar_nome(nome_pt), round(reg["lat_int"], 1), round(reg["lng_int"], 1))
                if not nome_pt or chave_dup in vistos_no_nivel:
                    continue

                lat_t, lng_t = garantir_terra_firme_costeira(
                    reg["lat_int"], reg["lng_int"], geometrias_costa, metadados_costa, arvore_costa
                )
                pt_reg = Point(lng_t, lat_t)
                pt_buf = pt_reg.buffer(0.04)

                # Coerência espacial com a divisão territorial mais abrangente do nível superior
                contido_no_pai = False
                for idx_pai in arvore_anterior.query(pt_buf):
                    if polys_nivel_anterior[int(idx_pai)].intersects(pt_buf):
                        contido_no_pai = True
                        break
                if not contido_no_pai:
                    continue

                geom_reg = reg.get("geom")
                caps_validas = []
                for cap in reg.get("capitais", []):
                    c_lat, c_lng = garantir_terra_firme_costeira(
                        cap["lat"], cap["lng"], geometrias_costa, metadados_costa, arvore_costa
                    )
                    nome_cap = limpar_prefixo_exibicao(cap.get("nome", ""))
                    if not nome_cap:
                        continue
                    pt_c = Point(c_lng, c_lat)
                    if geom_reg is not None:
                        if geom_reg.intersects(pt_c.buffer(0.08)):
                            caps_validas.append({"nome": nome_cap, "lat": c_lat, "lng": c_lng})
                        else:
                            caps_validas.append({"nome": nome_cap, "lat": lat_t, "lng": lng_t})
                    else:
                        if distancia_km(lat_t, lng_t, c_lat, c_lng) <= 120.0:
                            caps_validas.append({"nome": nome_cap, "lat": c_lat, "lng": c_lng})

                # Exige capital correspondente para validar o nível real
                if not caps_validas:
                    continue

                lat_r, lng_r = lat_t, lng_t
                if distancia_km(lat_r, lng_r, caps_validas[0]["lat"], caps_validas[0]["lng"]) < 15.0:
                    for dy in (0.14, -0.14, 0.08, -0.08):
                        cand_r = Point(lng_r, lat_r + dy)
                        if geom_reg is None or geom_reg.contains(cand_r):
                            lat_r = round(lat_r + dy, 4)
                            break

                vistos_no_nivel.add(chave_dup)
                if geom_reg is not None:
                    polys_nivel_atual.append(geom_reg)
                else:
                    polys_nivel_atual.append(pt_reg.buffer(0.35))

                features.append({
                    "type": "Feature",
                    "properties": {
                        "id": f"r{nivel_real}_{reg['shape_id']}",
                        "nome": nome_pt.upper(),
                        "pais": iso2,
                        "nivel": nivel_real,
                    },
                    "geometry": {"type": "Point", "coordinates": [lng_r, lat_r]},
                })

                for idx_c, cv in enumerate(caps_validas):
                    capitais_para_exportar.append({
                        "id": f"c{nivel_real}_{reg['shape_id']}_{idx_c}",
                        "nome": cv["nome"],
                        "pais": iso2,
                        "nivel": nivel_real,
                        "capital": nivel_real + 1,
                        "lat": cv["lat"],
                        "lng": cv["lng"],
                    })

            if not polys_nivel_atual:
                break
            polys_nivel_anterior = polys_nivel_atual
            arvore_anterior = STRtree(polys_nivel_anterior)

    with open(ARQUIVO_CACHE_CASCATA, "w", encoding="utf-8") as f_cache:
        json.dump(
            {
                "paises_validos": sorted(todos_n0),
                "capitais_nacionais_wd": capitais_nacionais_wd,
                "capitais_nacionais_gn": sedes_nacionais_gn,
                "capitais_regionais": capitais_para_exportar,
            },
            f_cache,
            ensure_ascii=False,
        )

    features.sort(key=lambda x: (x["properties"]["nivel"], x["properties"]["pais"], x["properties"]["nome"]))
    with open(ARQUIVO_SAIDA, "w", encoding="utf-8") as out:
        json.dump({"type": "FeatureCollection", "features": features}, out, ensure_ascii=False, separators=(",", ":"))

    resumo = {n: sum(1 for f in features if f["properties"]["nivel"] == n) for n in (0, 1, 2, 3)}
    duracao = round(time.time() - t0, 1)
    print(
        f"Concluído v16.0 em {duracao}s: {len(features)} rótulos salvos em {ARQUIVO_SAIDA} {resumo} | "
        f"{len(capitais_para_exportar)} capitais regionais validadas.",
        flush=True,
    )


if __name__ == "__main__":
    gerar_geojson()
