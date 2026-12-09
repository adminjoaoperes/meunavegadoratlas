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


def afastar_de_capital(lat, lng, cap_lat, cap_lng):
    """Evita que o rótulo da região fique exatamente em cima do nome da capital e seja ocultado pelo mapa."""
    if cap_lat is None or cap_lng is None:
        return lat, lng
    if distancia_km(lat, lng, cap_lat, cap_lng) < 22.0:
        return round(lat + 0.16, 5), lng
    return lat, lng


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
            "User-Agent": "AtlasMundialSeculoXXI/5.0 (https://github.com/adminjoaoperes/meunavegadoratlas)",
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
                headers={"User-Agent": "AtlasMundialSeculoXXI/5.0"},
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
                "User-Agent": "AtlasMundialSeculoXXI/5.0 (https://github.com/adminjoaoperes/meunavegadoratlas)",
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
            "wikidata": wd_qid,
            "cap_nome": cap_nome,
            "cap_lat": cap_lat,
            "cap_lng": cap_lng,
        })

    return registros_triangulados


def gerar_geojson():
    nomes_paises_pt = baixar_nomes_paises_pt()
    registros_osm = coletar_triangulacao_osm_wikidata()

    print("Baixando base completa do GeoNames (allCountries)...")
    req = urllib.request.Request(
        URL_GEONAMES, headers={"User-Agent": "AtlasMundialSeculoXXI/5.0"}
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        dados_zip = resp.read()

    contagem_admin = defaultdict(lambda: defaultdict(int))
    contagem_sedes = defaultdict(lambda: defaultdict(int))
    sedes_adm1_geonames = defaultdict(set)
    sedes_por_codigo_adm1 = {}
    adm1_coords_geonames = {}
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
                        adm1_cod = colunas[10]
                        if adm1_cod and (pais_iso, adm1_cod) not in sedes_por_codigo_adm1:
                            sedes_por_codigo_adm1[(pais_iso, adm1_cod)] = (
                                colunas[1],
                                round(float(colunas[4]), 5),
                                round(float(colunas[5]), 5),
                            )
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
                    lat_v = round(float(colunas[4]), 5)
                    lng_v = round(float(colunas[5]), 5)
                    if feature_code == "ADM1":
                        for c_nm in (colunas[1], colunas[2]):
                            n_c = normalizar_nome(c_nm)
                            if n_c and (pais_iso, n_c) not in adm1_coords_geonames:
                                adm1_coords_geonames[(pais_iso, n_c)] = (lat_v, lng_v)
                    entidades_admin.append((
                        colunas[0],
                        colunas[1],
                        colunas[2],
                        lat_v,
                        lng_v,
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

        gn_coord = adm1_coords_geonames.get((pais_iso, nm_norm)) or adm1_coords_geonames.get((pais_iso, nm_local_norm))
        if gn_coord and reg.get("cap_lat") is not None:
            d_osm = distancia_km(reg["lat"], reg["lng"], reg["cap_lat"], reg["cap_lng"])
            d_gn = distancia_km(gn_coord[0], gn_coord[1], reg["cap_lat"], reg["cap_lng"])
            if d_gn < d_osm * 0.85:
                reg["lat"], reg["lng"] = gn_coord[0], gn_coord[1]

        # Evita sobreposição visual com a capital (ex: Arica y Parinacota / La Paz)
        reg["lat"], reg["lng"] = afastar_de_capital(reg["lat"], reg["lng"], reg.get("cap_lat"), reg.get("cap_lng"))

        adm1_vistos_norm.add((pais_iso, nm_norm))
        if nm_local_norm:
            adm1_vistos_norm.add((pais_iso, nm_local_norm))
        adm1_coords_por_nome[(pais_iso, nm_norm)].append((reg["lat"], reg["lng"]))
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

    # 3. Complemento GARANTIDO por divisão faltante (nunca bloqueia o país inteiro se um bloco OSM falhar!)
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
            if not nm_norm or (pais_iso, nm_norm) in adm1_vistos_norm:
                continue
            # Verifica se já existe rótulo Nível 1 a menos de 45 km (evita duplicata por diferença de grafia)
            ja_coberto_perto = any(
                distancia_km(lat, lng, alat, alng) < 45.0
                for (p_i, _), coords in adm1_coords_por_nome.items()
                if p_i == pais_iso
                for alat, alng in coords
            )
            if ja_coberto_perto:
                continue

            sede_gn = sedes_por_codigo_adm1.get((pais_iso, adm1))
            cap_nome_gn = sede_gn[0] if sede_gn else ""
            cap_lat_gn = sede_gn[1] if sede_gn else None
            cap_lng_gn = sede_gn[2] if sede_gn else None

            lat, lng = afastar_de_capital(lat, lng, cap_lat_gn, cap_lng_gn)
            adm1_vistos_norm.add((pais_iso, nm_norm))
            adm1_coords_por_nome[(pais_iso, nm_norm)].append((lat, lng))
            nivel = 1

            registros_adm1_validados.append({
                "osm_id": f"gn_{gid}",
                "iso": pais_iso,
                "iso_3166_2": "",
                "nome": limpar_prefixo_exibicao(nome),
                "nome_local": limpar_prefixo_exibicao(nome),
                "lat": lat,
                "lng": lng,
                "wikidata": "",
                "cap_nome": cap_nome_gn,
                "cap_lat": cap_lat_gn,
                "cap_lng": cap_lng_gn,
            })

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

    # Salva cache completo (OSM + complemento garantido GeoNames) para o atualizar_capitais.py
    with open(ARQUIVO_CACHE_TRIANGULACAO, "w", encoding="utf-8") as f_cache:
        json.dump(registros_adm1_validados, f_cache, ensure_ascii=False)

    # 4. RELATÓRIO DE AUDITORIA GLOBAL AUTOMÁTICA (195+ países)
    gerados_por_pais = defaultdict(int)
    capitais_por_pais = defaultdict(int)
    for r in registros_adm1_validados:
        gerados_por_pais[r["iso"]] += 1
        if r.get("cap_lat") is not None:
            capitais_por_pais[r["iso"]] += 1

    divergencias = []
    for pais_iso, c in sorted(contagem_admin.items()):
        eh_territorio_especial = (c["PCLS"] + c["PCLD"] + c["TERR"]) > 0 and (c["PCLI"] + c["PCLIX"]) == 0
        eh_micro_entidade = eh_territorio_especial or (c["ADM2"] == 0 and pop_pais[pais_iso] < 250000)
        if eh_micro_entidade:
            continue
        esperado = c["ADM1"]
        obtido = gerados_por_pais[pais_iso]
        caps = capitais_por_pais[pais_iso]
        if esperado >= 2 and (obtido < esperado or caps < obtido):
            divergencias.append(f"{pais_iso} ({nomes_paises_pt.get(pais_iso, pais_iso)}): {obtido}/{esperado} divisões, {caps} capitais")

    print("=== AUDITORIA GLOBAL DE DIVISÕES DE NÍVEL 1 ===")
    print(f"Total mundial validado: {len(registros_adm1_validados)} divisões de Nível 1.")
    if divergencias:
        print(f"Países com diferença ({len(divergencias)}):")
        for d in divergencias:
            print("  - " + d)
    else:
        print("100% dos países auditados estão completos!")

    features.sort(key=lambda x: (x["properties"]["nivel"], -x["properties"]["pop"]))
    for feat in features:
        del feat["properties"]["pop"]

    geojson = {"type": "FeatureCollection", "features": features}

    with open(ARQUIVO_SAIDA, "w", encoding="utf-8") as out:
        json.dump(geojson, out, ensure_ascii=False, separators=(",", ":"))

    print(f"Concluído: {len(features)} rótulos salvos em {ARQUIVO_SAIDA}.")


if __name__ == "__main__":
    gerar_geojson()
