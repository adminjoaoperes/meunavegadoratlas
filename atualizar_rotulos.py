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

URL_GEONAMES = "https://download.geonames.org/export/dump/allCountries.zip"
URL_WIKIDATA_SPARQL = "https://query.wikidata.org/sparql"
OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]
ARQUIVO_SAIDA = "rotulos_admin.geojson"
ARQUIVO_CACHE_TRIANGULACAO = "_triangulacao_adm1.json"


def normalizar_nome(texto):
    if not texto:
        return ""
    texto = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    texto = re.sub(r"\s*\([^)]*\)", "", texto)
    texto = re.sub(
        r"^(Wilaya|Provincia|Estado|Region|Prefecture|Oblast|Distrito|Departement|Departamento|Department|Cercle|Governorate|Gouvernorat)\s+(de\s+la|de\s+las|de\s+los|de|del|do|da|dos|das|des|du|of|d')?\s*",
        "",
        texto,
        flags=re.IGNORECASE,
    )
    texto = re.sub(
        r"\s+(Province|Provincia|State|Estado|Region|Prefecture|Oblast|District|Distrito|Department|Departamento|Departement|Governorate|ili|Buyuksehir Belediyesi)$",
        "",
        texto,
        flags=re.IGNORECASE,
    )
    return re.sub(r"[^a-z0-9]", "", texto.lower()).replace("k", "c")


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
        r"^(Região|Region|Région|Wilaya|Provincia|Província|Estado|Département|Departamento|Department|Governorate|Gouvernorat)\s+(de\s+la|de\s+las|de\s+los|de|del|do|da|dos|das|des|du|of|d')?\s*",
        "",
        texto,
        flags=re.IGNORECASE,
    ).strip()
    limpo = re.sub(
        r"\s+(Province|Província|Provincia|State|Estado|Region|Região|Région|Department|Departamento|Département|Governorate)$",
        "",
        limpo,
        flags=re.IGNORECASE,
    ).strip()
    return limpo or texto


def ponto_no_anel(lon, lat, anel):
    dentro = False
    n = len(anel)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = anel[i]
        xj, yj = anel[j]
        if ((yi > lat) != (yj > lat)) and (lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi):
            dentro = not dentro
        j = i
    return dentro


def dist_min_borda(lon, lat, anel):
    melhor = float("inf")
    n = len(anel)
    for i in range(n - 1):
        x1, y1 = anel[i]
        x2, y2 = anel[i + 1]
        dx, dy = x2 - x1, y2 - y1
        if dx == 0 and dy == 0:
            d = math.hypot(lon - x1, lat - y1)
        else:
            t = max(0.0, min(1.0, ((lon - x1) * dx + (lat - y1) * dy) / (dx * dx + dy * dy)))
            d = math.hypot(lon - (x1 + t * dx), lat - (y1 + t * dy))
        if d < melhor:
            melhor = d
    return melhor


def construir_aneis_outer(el):
    segmentos = []
    for m in el.get("members", []):
        if m.get("type") == "way" and m.get("role") in ("outer", "") and m.get("geometry"):
            pts = [(round(p["lon"], 4), round(p["lat"], 4)) for p in m["geometry"] if "lat" in p and "lon" in p]
            if len(pts) >= 2:
                segmentos.append(pts)

    if not segmentos:
        return []

    aneis = []
    usados = [False] * len(segmentos)

    for idx in range(len(segmentos)):
        if usados[idx]:
            continue
        usados[idx] = True
        cadeia = list(segmentos[idx])
        mudou = True
        while mudou and cadeia[0] != cadeia[-1]:
            mudou = False
            for j in range(len(segmentos)):
                if usados[j]:
                    continue
                seg = segmentos[j]
                if seg[0] == cadeia[-1]:
                    cadeia.extend(seg[1:])
                    usados[j] = True
                    mudou = True
                    break
                elif seg[-1] == cadeia[-1]:
                    cadeia.extend(reversed(seg[:-1]))
                    usados[j] = True
                    mudou = True
                    break
                elif seg[-1] == cadeia[0]:
                    cadeia = seg[:-1] + cadeia
                    usados[j] = True
                    mudou = True
                    break
                elif seg[0] == cadeia[0]:
                    cadeia = list(reversed(seg[1:])) + cadeia
                    usados[j] = True
                    mudou = True
                    break
        if len(cadeia) >= 4:
            if cadeia[0] != cadeia[-1]:
                cadeia.append(cadeia[0])
            aneis.append(cadeia)

    return aneis


def calcular_centro_interno_geom(el, lat_fallback, lng_fallback):
    aneis = construir_aneis_outer(el)
    if not aneis:
        return lat_fallback, lng_fallback

    melhor_anel = None
    maior_area = -1.0
    melhor_cx, melhor_cy = None, None

    for anel in aneis:
        area2 = 0.0
        cx = 0.0
        cy = 0.0
        for i in range(len(anel) - 1):
            x0, y0 = anel[i]
            x1, y1 = anel[i + 1]
            cross = x0 * y1 - x1 * y0
            area2 += cross
            cx += (x0 + x1) * cross
            cy += (y0 + y1) * cross
        area_abs = abs(area2) * 0.5
        if area_abs > maior_area and area2 != 0:
            maior_area = area_abs
            melhor_anel = anel
            melhor_cx = cx / (3.0 * area2)
            melhor_cy = cy / (3.0 * area2)

    if melhor_anel is None:
        return lat_fallback, lng_fallback

    if ponto_no_anel(melhor_cx, melhor_cy, melhor_anel):
        return round(melhor_cy, 5), round(melhor_cx, 5)

    xs = [p[0] for p in melhor_anel]
    ys = [p[1] for p in melhor_anel]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)

    melhor_pt = None
    maior_prof = -1.0
    passos = 14
    for ix in range(1, passos):
        px = min_x + (max_x - min_x) * (ix / passos)
        for iy in range(1, passos):
            py = min_y + (max_y - min_y) * (iy / passos)
            if ponto_no_anel(px, py, melhor_anel):
                prof = dist_min_borda(px, py, melhor_anel)
                if prof > maior_prof:
                    maior_prof = prof
                    melhor_pt = (py, px)

    if melhor_pt is not None:
        return round(melhor_pt[0], 5), round(melhor_pt[1], 5)

    return lat_fallback, lng_fallback


def baixar_nomes_paises_pt():
    nomes_pt = {}
    query = """
    SELECT DISTINCT ?iso ?countryLabel WHERE {
      ?country wdt:P297 ?iso .
      SERVICE wikibase:label { bd:serviceParam wikibase:language "pt,en". }
    }
    """
    url = URL_WIKIDATA_SPARQL + "?format=json&query=" + urllib.parse.quote(query)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "AtlasMundialSeculoXXI/4.7 (https://github.com/adminjoaoperes/meunavegadoratlas)",
            "Accept": "application/sparql-results+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            dados = json.loads(resp.read().decode("utf-8"))
        for b in dados.get("results", {}).get("bindings", []):
            iso = b.get("iso", {}).get("value", "").upper()
            lbl = b.get("countryLabel", {}).get("value", "")
            if iso and lbl and not lbl.startswith("Q") and iso not in nomes_pt:
                nomes_pt[iso] = lbl
    except Exception as e:
        print(f"Aviso nomes países Wikidata: {e}")
    return nomes_pt


def consultar_overpass_bloco(bbox_str, nome_bloco):
    """Query leve e rápida (v4.5) com adição de nós 'label' sem sobrecarregar o Overpass."""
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
                headers={"User-Agent": "AtlasMundialSeculoXXI/4.7"},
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

    print(f"FALHA definitiva no bloco [{nome_bloco}] após 4 tentativas.")
    return []


def centralizar_lotes_relacoes(registros_validados, relacoes_por_id):
    """
    Para relações sem nó 'label' oficial no OSM, consulta 'out geom;' em lotes pequenos de 25 IDs
    (rápido e seguro) para centralizar o rótulo estritamente dentro da área (ex: Lualaba).
    """
    ids_para_centralizar = []
    for reg in registros_validados:
        if not reg.get("tem_no_label"):
            ids_para_centralizar.append(reg["osm_id"])

    centros_corrigidos = {}
    tamanho_lote = 25
    for i in range(0, len(ids_para_centralizar), tamanho_lote):
        lote = ids_para_centralizar[i : i + tamanho_lote]
        ids_str = ",".join(str(x) for x in lote)
        query = f"[out:json][timeout:35];relation(id:{ids_str});out geom;"
        payload = urllib.parse.urlencode({"data": query}).encode("utf-8")
        endpoint = OVERPASS_ENDPOINTS[(i // tamanho_lote) % len(OVERPASS_ENDPOINTS)]
        try:
            req = urllib.request.Request(
                endpoint,
                data=payload,
                headers={"User-Agent": "AtlasMundialSeculoXXI/4.7"},
            )
            with urllib.request.urlopen(req, timeout=45) as resp:
                texto = resp.read().decode("utf-8").strip()
                if texto.startswith("{"):
                    dados = json.loads(texto)
                    for el in dados.get("elements", []):
                        if el.get("type") == "relation":
                            eid = el.get("id")
                            orig = relacoes_por_id.get(eid, {}).get("center", {})
                            lat_f = round(float(orig.get("lat", 0)), 5)
                            lng_f = round(float(orig.get("lon", 0)), 5)
                            centros_corrigidos[eid] = calcular_centro_interno_geom(el, lat_f, lng_f)
        except Exception:
            pass
        time.sleep(1.2)

    for reg in registros_validados:
        eid = reg["osm_id"]
        if eid in centros_corrigidos:
            reg["lat"], reg["lng"] = centros_corrigidos[eid]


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
        SELECT DISTINCT ?item ?itemLabel ?iso ?capLabel ?capCoord WHERE {{
          VALUES ?item {{ {valores_q} }}
          OPTIONAL {{
            ?item wdt:P17 ?country .
            ?country wdt:P297 ?iso .
          }}
          OPTIONAL {{
            ?item wdt:P36 ?cap .
            ?cap wdt:P625 ?capCoord .
          }}
          SERVICE wikibase:label {{ bd:serviceParam wikibase:language "pt,en,fr,es". }}
        }}
        """
        url = URL_WIKIDATA_SPARQL + "?format=json&query=" + urllib.parse.quote(query)
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "AtlasMundialSeculoXXI/4.7 (https://github.com/adminjoaoperes/meunavegadoratlas)",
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
                iso = b.get("iso", {}).get("value", "").upper()
                cap_lbl = b.get("capLabel", {}).get("value", "")
                cap_coord = b.get("capCoord", {}).get("value", "")

                cap_lat, cap_lng = None, None
                m = re.match(r"Point\(([-\d.]+)\s+([-\d.]+)\)", cap_coord)
                if m and cap_lbl and not cap_lbl.startswith("Q"):
                    cap_lng = round(float(m.group(1)), 5)
                    cap_lat = round(float(m.group(2)), 5)

                if qid:
                    atual = wd_info.get(qid, {})
                    wd_info[qid] = {
                        "label_pt": lbl if (lbl and not lbl.startswith("Q")) else atual.get("label_pt", ""),
                        "iso": iso or atual.get("iso", ""),
                        "cap_nome": cap_lbl if cap_lat is not None else atual.get("cap_nome", ""),
                        "cap_lat": cap_lat if cap_lat is not None else atual.get("cap_lat"),
                        "cap_lng": cap_lng if cap_lng is not None else atual.get("cap_lng"),
                    }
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

        nome_bruto = (
            info_wd.get("label_pt")
            or tags.get("name:pt")
            or tags.get("name")
            or tags.get("int_name")
            or ""
        )
        if not nome_bruto:
            continue

        lat_rotulo = round(float(center["lat"]), 5)
        lng_rotulo = round(float(center["lon"]), 5)
        tem_no_label = False

        cap_nome = ""
        cap_lat = None
        cap_lng = None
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
                tem_no_label = True
            elif role in ("admin_centre", "capital") and cap_lat is None:
                ntags = no.get("tags", {})
                cap_nome = ntags.get("name:pt") or ntags.get("name") or ntags.get("int_name") or ""
                cap_lat = round(float(no["lat"]), 5)
                cap_lng = round(float(no["lon"]), 5)

        if cap_lat is None and info_wd.get("cap_lat") is not None:
            cap_nome = info_wd.get("cap_nome", "")
            cap_lat = info_wd.get("cap_lat")
            cap_lng = info_wd.get("cap_lng")

        registros_triangulados.append({
            "osm_id": osm_id,
            "iso": iso,
            "iso_3166_2": iso_3166_2,
            "nome": limpar_prefixo_exibicao(nome_bruto),
            "nome_local": limpar_prefixo_exibicao(tags.get("name", "") or nome_bruto),
            "lat": lat_rotulo,
            "lng": lng_rotulo,
            "tem_no_label": tem_no_label,
            "wikidata": wd_qid,
            "cap_nome": cap_nome,
            "cap_lat": cap_lat,
            "cap_lng": cap_lng,
        })

    return registros_triangulados, relacoes_por_id


def gerar_geojson():
    nomes_paises_pt = baixar_nomes_paises_pt()
    registros_osm, relacoes_por_id = coletar_triangulacao_osm_wikidata()

    print("Baixando base completa do GeoNames (allCountries)...")
    req = urllib.request.Request(
        URL_GEONAMES, headers={"User-Agent": "AtlasMundialSeculoXXI/4.7"}
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        dados_zip = resp.read()

    contagem_admin = defaultdict(lambda: defaultdict(int))
    contagem_sedes = defaultdict(lambda: defaultdict(int))
    sedes_adm1_geonames = defaultdict(set)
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
                    if feature_code in ("PPLC", "PPLA"):
                        for c_nm in (colunas[1], colunas[2]):
                            n_c = normalizar_nome(c_nm)
                            if n_c:
                                sedes_adm1_geonames[pais_iso].add(n_c)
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
    adm1_vistos_norm = set()
    adm1_coords_por_nome = defaultdict(list)

    # 1. Países (Nível 0) e Territórios Especiais (Nível 4)
    for gid, nome, nome_ascii, lat, lng, fcode, pais_iso, adm1, adm2, adm3, pop in entidades_admin:
        if fcode not in ("PCLI", "PCLIX", "PCLS", "PCLD", "TERR"):
            continue
        if pais_iso in vistas_pais:
            continue

        c = contagem_admin[pais_iso]
        eh_territorio_especial = (c["PCLS"] + c["PCLD"] + c["TERR"]) > 0 and (c["PCLI"] + c["PCLIX"]) == 0
        nivel = 4 if eh_territorio_especial else 0
        nome_exibicao = nomes_paises_pt.get(pais_iso, nome)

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
    for gid, nome, nome_ascii, lat, lng, fcode, pais_iso, adm1, adm2, adm3, pop in entidades_admin:
        if fcode == "ADM1":
            for cand in (nome, nome_ascii, limpar_prefixo_exibicao(nome), limpar_prefixo_exibicao(nome_ascii)):
                n_cand = normalizar_nome(cand)
                if n_cand:
                    adm1_oficiais_geonames[pais_iso].add(n_cand)

    qtd_osm_por_pais = defaultdict(int)
    for reg in registros_osm:
        qtd_osm_por_pais[reg["iso"]] += 1

    # 2. Rótulos triangulados (OSM Overpass + Wikidata)
    registros_ordenados = sorted(
        registros_osm,
        key=lambda r: (
            0 if r.get("iso_3166_2") else 1,
            0 if r.get("cap_lat") is not None else 1,
            r.get("osm_id", 0),
        ),
    )
    paises_cobertos_osm = set()
    registros_adm1_validados = []

    for reg in registros_ordenados:
        pais_iso = reg["iso"]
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

        eh_nivel_1_real = True
        if pais_inflado_no_osm and not reg.get("iso_3166_2"):
            bate_nome = (nm_norm in oficiais_pais) or (nm_local_norm in oficiais_pais)
            bate_capital = bool(cap_norm and cap_norm in sedes_pais)
            if not bate_nome and not bate_capital:
                eh_nivel_1_real = False

        if not eh_nivel_1_real:
            if (pais_iso, nm_norm) not in adm1_vistos_norm:
                features.append({
                    "type": "Feature",
                    "properties": {
                        "id": f"osm_{reg['osm_id']}",
                        "nome": reg["nome"].upper(),
                        "pais": pais_iso,
                        "nivel": 2,
                        "pop": 15000,
                    },
                    "geometry": {"type": "Point", "coordinates": [reg["lng"], reg["lat"]]},
                })
            continue

        if (pais_iso, nm_norm) in adm1_vistos_norm:
            continue

        adm1_vistos_norm.add((pais_iso, nm_norm))
        if nm_local_norm:
            adm1_vistos_norm.add((pais_iso, nm_local_norm))
        paises_cobertos_osm.add(pais_iso)
        registros_adm1_validados.append(reg)

    # Centraliza internamente (Polylabel em lotes de 25) apenas as divisões validadas
    print("Centralizando rótulos dentro das fronteiras...")
    centralizar_lotes_relacoes(registros_adm1_validados, relacoes_por_id)

    for reg in registros_adm1_validados:
        nm_norm = normalizar_nome(reg["nome"])
        adm1_coords_por_nome[(reg["iso"], nm_norm)].append((reg["lat"], reg["lng"]))
        features.append({
            "type": "Feature",
            "properties": {
                "id": f"osm_{reg['osm_id']}",
                "nome": reg["nome"].upper(),
                "pais": reg["iso"],
                "nivel": 1,
                "pop": 50000,
            },
            "geometry": {"type": "Point", "coordinates": [reg["lng"], reg["lat"]]},
        })

    with open(ARQUIVO_CACHE_TRIANGULACAO, "w", encoding="utf-8") as f_cache:
        json.dump(registros_adm1_validados, f_cache, ensure_ascii=False)
    print(f"Cache validado salvo com {len(registros_adm1_validados)} divisões reais de Nível 1.")

    # 3. Complemento GeoNames para ADM1 (países sem retorno OSM) + ADM2 e ADM3 globais
    for gid, nome, nome_ascii, lat, lng, fcode, pais_iso, adm1, adm2, adm3, pop in entidades_admin:
        if fcode in ("PCLI", "PCLIX", "PCLS", "PCLD", "TERR"):
            continue

        c = contagem_admin[pais_iso]
        modo = estrutura_pais.get(pais_iso, "APENAS_ADM1")
        eh_territorio_especial = (c["PCLS"] + c["PCLD"] + c["TERR"]) > 0 and (c["PCLI"] + c["PCLIX"]) == 0
        eh_micro_entidade = eh_territorio_especial or (c["ADM2"] == 0 and pop_pais[pais_iso] < 250000)

        if eh_micro_entidade:
            continue

        nm_norm = normalizar_nome(nome_ascii or nome)

        if fcode == "ADM1":
            if pais_iso in paises_cobertos_osm:
                continue
            if not nm_norm or (pais_iso, nm_norm) in adm1_vistos_norm:
                continue
            adm1_vistos_norm.add((pais_iso, nm_norm))
            adm1_coords_por_nome[(pais_iso, nm_norm)].append((lat, lng))
            nivel = 1

        elif fcode == "ADM2":
            if modo != "USA_ADM2":
                continue
            if nm_norm and any(
                distancia_km(lat, lng, alat, alng) < 35.0
                for alat, alng in adm1_coords_por_nome.get((pais_iso, nm_norm), [])
            ):
                continue
            nivel = 2

        elif fcode == "ADM3":
            if modo == "PULA_ADM2_USA_ADM3":
                if pop > 0 and pop < 5000:
                    continue
                if nm_norm and any(
                    distancia_km(lat, lng, alat, alng) < 35.0
                    for alat, alng in adm1_coords_por_nome.get((pais_iso, nm_norm), [])
                ):
                    continue
                nivel = 2
            elif (
                modo == "USA_ADM2"
                and c["ADM3"] <= 1500
                and contagem_sedes[pais_iso]["PPLA3"] >= 10
            ):
                nivel = 3
            else:
                continue

        else:
            continue

        features.append({
            "type": "Feature",
            "properties": {
                "id": gid,
                "nome": limpar_prefixo_exibicao(nome).upper(),
                "pais": pais_iso,
                "nivel": nivel,
                "pop": pop,
            },
            "geometry": {"type": "Point", "coordinates": [lng, lat]},
        })

    features.sort(key=lambda x: (x["properties"]["nivel"], -x["properties"]["pop"]))
    for feat in features:
        del feat["properties"]["pop"]

    geojson = {"type": "FeatureCollection", "features": features}

    with open(ARQUIVO_SAIDA, "w", encoding="utf-8") as out:
        json.dump(geojson, out, ensure_ascii=False, separators=(",", ":"))

    print(f"Concluído: {len(features)} rótulos triangulados salvos em {ARQUIVO_SAIDA}.")


if __name__ == "__main__":
    gerar_geojson()