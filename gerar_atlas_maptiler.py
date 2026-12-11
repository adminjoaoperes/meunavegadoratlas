import csv
import gzip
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

WIKIDATA_SPARQL_URL = "https://query.wikidata.org/sparql"

GEONAMES_URLS = {
    "cities500": [
        "https://download.geonames.org/export/dump/cities500.zip",
        "http://download.geonames.org/export/dump/cities500.zip",
    ],
    "admin1": [
        "https://download.geonames.org/export/dump/admin1CodesASCII.txt",
        "http://download.geonames.org/export/dump/admin1CodesASCII.txt",
    ],
    "admin2": [
        "https://download.geonames.org/export/dump/admin2Codes.txt",
        "http://download.geonames.org/export/dump/admin2Codes.txt",
    ],
    "country": [
        "https://download.geonames.org/export/dump/countryInfo.txt",
        "http://download.geonames.org/export/dump/countryInfo.txt",
    ],
}

ARQUIVO_CAPITAIS_SAIDA = "capitais.geojson"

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
        r"^(?:Wilaya|Wilāyat|Provincia|Província|Province|Estado|Região|Región|Region|Région|Prefecture|"
        r"Oblast|Distrito|Département|Departamento|Department|Governorate|County|Condado|"
        r"Arrondissement|Município|Municipio|Voivodeship|Krai|Okrug|Canton|Cantão|"
        r"Delegation\s+of|Délégation\s+de|Daïra\s+de|Daira\s+de)\s+(?:de\s+la|de\s+las|de\s+los|de|del|do|da|dos|das|des|du|of|d')?\s*",
        "",
        s,
        flags=re.IGNORECASE,
    ).strip()
    s = re.sub(
        r"\s+(?:Department|Département|Departamento|Province|Provincia|Província|Region|Região|"
        r"Región|Région|State|Estado|District|Distrito|Prefecture|Governorate|County|Oblast|"
        r"Municipality|Município|Municipio|City|Shi|Pref\.|Area|Autonomous\s+Prefecture)$",
        "",
        s,
        flags=re.IGNORECASE,
    ).strip()
    s = re.sub(r"\b(?:y|e|and|et|de|del|do|da|dos|das|la|las|los|le|les|of|the)\b", " ", s, flags=re.IGNORECASE)
    return re.sub(r"[^a-z0-9]", "", s.lower()).replace("k", "c").replace("y", "i")


def distancia_km(lat1, lng1, lat2, lng2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def baixar_bytes(url, timeout=60):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        return gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw


def baixar_com_fallback(urls, timeout=60):
    ultimo_erro = None
    for u in urls:
        for tentativa in range(3):
            try:
                return baixar_bytes(u, timeout=timeout)
            except Exception as e:
                ultimo_erro = e
                print(f"Aviso ao baixar {u} (tentativa {tentativa + 1}/3): {e}", flush=True)
                time.sleep(2 * (tentativa + 1))
    raise RuntimeError(f"Falha ao baixar {urls[0]}: {ultimo_erro}")


def consultar_wikidata_sparql(query):
    url = f"{WIKIDATA_SPARQL_URL}?format=json&query={urllib.parse.quote(query)}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "AtlasMundialSeculoXXI/57.4 (https://minjoaoperes.github.io; contact@minjoaoperes.github.io)",
            "Accept": "application/sparql-results+json",
        },
    )
    for tentativa in range(4):
        try:
            with urllib.request.urlopen(req, timeout=50) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            print(f"Aviso SPARQL (tentativa {tentativa + 1}/4): {e}", flush=True)
            time.sleep(2.5 * (tentativa + 1))
    return None


def parse_wkt_point(wkt_str):
    if not wkt_str:
        return None
    m = re.search(r"Point\(([-\d\.]+)\s+([-\d\.]+)\)", wkt_str)
    if not m:
        return None
    return round(float(m.group(1)), 5), round(float(m.group(2)), 5)


def carregar_wikidata_n0_n1(isos_lista):
    print("Consultando países e capitais nacionais (Nível 0) no Wikidata...", flush=True)
    sparql_n0 = """
    SELECT DISTINCT ?iso ?paisLabel ?capLabel ?coord WHERE {
      ?pais wdt:P297 ?iso ;
            wdt:P36 ?cap .
      ?cap wdt:P625 ?coord .
      FILTER NOT EXISTS { ?pais wdt:P576 ?extinto . }
      SERVICE wikibase:label { bd:serviceParam wikibase:language "pt,pt-br,en,es,fr". }
    }
    """
    res_n0 = consultar_wikidata_sparql(sparql_n0)
    capitais_n0 = []
    pais_nome_wd = {}
    vistos_n0 = set()

    if res_n0:
        for b in res_n0.get("results", {}).get("bindings", []):
            iso = b.get("iso", {}).get("value", "").upper().strip()
            pais_lbl = b.get("paisLabel", {}).get("value", "").strip()
            cap_lbl = b.get("capLabel", {}).get("value", "").strip()
            coords = parse_wkt_point(b.get("coord", {}).get("value", ""))
            if not iso or not cap_lbl or not coords or re.match(r"^Q\d+$", cap_lbl):
                continue
            if pais_lbl and not re.match(r"^Q\d+$", pais_lbl):
                pais_nome_wd[iso] = pais_lbl
            chave = (iso, normalizar(cap_lbl))
            if chave in vistos_n0:
                continue
            vistos_n0.add(chave)
            capitais_n0.append({
                "iso": iso,
                "pais": pais_nome_wd.get(iso, pais_lbl or iso),
                "nome": cap_lbl,
                "lng": coords[0],
                "lat": coords[1],
            })

    print(f"Wikidata Nível 0 carregado: {len(capitais_n0)} capitais nacionais.", flush=True)

    print("Consultando divisões de 1º nível e capitais (Nível 1) no Wikidata em lotes...", flush=True)
    capitais_n1 = []
    vistos_n1 = set()

    lote_tam = 30
    for i in range(0, len(isos_lista), lote_tam):
        lote = isos_lista[i : i + lote_tam]
        valores_iso = " ".join(f'"{code}"' for code in lote)
        sparql_n1 = f"""
        SELECT DISTINCT ?iso ?sub ?subLabelPt ?subLabelEn ?subLabelEs ?subLabelFr ?capLabel ?coord ?subCoord ?instancia ?propCap ?rankCap ?inicioCap WHERE {{
          VALUES ?iso {{ {valores_iso} }}
          ?pais wdt:P297 ?iso ;
                wdt:P150 ?sub .
          FILTER NOT EXISTS {{ ?sub wdt:P576 ?extinto . }}
          OPTIONAL {{
            ?sub ?propCap ?stmtCap .
            VALUES ?propCap {{ p:P36 p:P159 }}
            ?stmtCap ?psProp ?cap ;
                     wikibase:rank ?rankCap .
            VALUES ?psProp {{ ps:P36 ps:P159 }}
            FILTER(?rankCap != wikibase:DeprecatedRank)
            FILTER NOT EXISTS {{ ?stmtCap pq:P582 ?fimCap . }}
            OPTIONAL {{ ?stmtCap pq:P580 ?inicioCap . }}
            ?cap wdt:P625 ?coord .
          }}
          OPTIONAL {{ ?sub wdt:P625 ?subCoord . }}
          OPTIONAL {{ ?sub wdt:P31 ?instancia . }}
          OPTIONAL {{ ?sub rdfs:label ?subLabelPt . FILTER(LANG(?subLabelPt) IN ("pt", "pt-br")) }}
          OPTIONAL {{ ?sub rdfs:label ?subLabelEn . FILTER(LANG(?subLabelEn) = "en") }}
          OPTIONAL {{ ?sub rdfs:label ?subLabelEs . FILTER(LANG(?subLabelEs) = "es") }}
          OPTIONAL {{ ?sub rdfs:label ?subLabelFr . FILTER(LANG(?subLabelFr) = "fr") }}
          SERVICE wikibase:label {{ bd:serviceParam wikibase:language "pt,pt-br,en,es,fr,de,it". }}
        }}
        """
        res_n1 = consultar_wikidata_sparql(sparql_n1)
        if not res_n1:
            continue

        bindings = res_n1.get("results", {}).get("bindings", [])
        inst_por_sub = defaultdict(set)
        melhor_por_sub = {}

        for b in bindings:
            su = b.get("sub", {}).get("value", "")
            if su and "instancia" in b:
                inst_por_sub[su].add(b["instancia"]["value"].rsplit("/", 1)[-1])

        for b in bindings:
            iso = b.get("iso", {}).get("value", "").upper().strip()
            sub_uri = b.get("sub", {}).get("value", "")
            if not iso or not sub_uri:
                continue

            lbl_pt = b.get("subLabelPt", {}).get("value", "").strip()
            lbl_en = b.get("subLabelEn", {}).get("value", "").strip()
            lbl_es = b.get("subLabelEs", {}).get("value", "").strip()
            lbl_fr = b.get("subLabelFr", {}).get("value", "").strip()
            regiao_nome = lbl_pt or lbl_en or lbl_es or lbl_fr

            cap_lbl = b.get("capLabel", {}).get("value", "").strip()
            coords = parse_wkt_point(b.get("coord", {}).get("value", ""))

            prop_uri = b.get("propCap", {}).get("value", "")
            rank_uri = b.get("rankCap", {}).get("value", "")
            inicio_str = b.get("inicioCap", {}).get("value", "")[:10]

            eh_preferido = 1 if "PreferredRank" in rank_uri else 0
            eh_p36 = 1 if prop_uri.endswith("/P36") else 0

            if (not cap_lbl or not coords) and regiao_nome and not re.match(r"^Q\d+$", regiao_nome):
                sub_coords = parse_wkt_point(b.get("subCoord", {}).get("value", ""))
                insts = inst_por_sub.get(sub_uri, set())
                if sub_coords and (insts & QIDS_MUNICIPIO):
                    cap_lbl = regiao_nome
                    coords = sub_coords

            if not cap_lbl or not coords or re.match(r"^Q\d+$", cap_lbl):
                continue

            chave_sub = (iso, sub_uri)
            if chave_sub in vistos_n1:
                continue

            # Prioriza: 1) PreferredRank, 2) data de início mais recente (ex.: Allada 2016 > Ouidah), 3) P36 > P159
            score_cap = (eh_preferido, inicio_str, eh_p36)
            if chave_sub not in melhor_por_sub or score_cap > melhor_por_sub[chave_sub][0]:
                melhor_por_sub[chave_sub] = (score_cap, {
                    "iso": iso,
                    "pais": pais_nome_wd.get(iso, iso),
                    "regiao": regiao_nome if regiao_nome and not re.match(r"^Q\d+$", regiao_nome) else cap_lbl,
                    "nome": cap_lbl,
                    "lng": coords[0],
                    "lat": coords[1],
                })

        for chave_sub, (_, item_n1) in melhor_por_sub.items():
            vistos_n1.add(chave_sub)
            capitais_n1.append(item_n1)

        time.sleep(0.25)

    print(f"Wikidata Nível 1 carregado: {len(capitais_n1)} capitais de 1ª subdivisão.", flush=True)
    return capitais_n0, capitais_n1, pais_nome_wd


def carregar_geonames_completo():
    print("Baixando bases do GeoNames (countryInfo, admin1, admin2 e cities500)...", flush=True)
    pais_gn_por_iso = {}
    isos_todos = []
    txt_country = baixar_com_fallback(GEONAMES_URLS["country"]).decode("utf-8", errors="replace")
    for linha in txt_country.splitlines():
        if not linha or linha.startswith("#"):
            continue
        partes = linha.split("\t")
        if len(partes) >= 5:
            iso = partes[0].strip().upper()
            nome = partes[4].strip()
            if len(iso) == 2:
                pais_gn_por_iso[iso] = nome
                isos_todos.append(iso)

    nomes_admin1 = {}
    txt_admin1 = baixar_com_fallback(GEONAMES_URLS["admin1"]).decode("utf-8", errors="replace")
    for linha in txt_admin1.splitlines():
        partes = linha.split("\t")
        if len(partes) >= 2:
            nomes_admin1[partes[0].strip()] = partes[1].strip()

    nomes_admin2 = {}
    total_adm2_oficiais_por_iso = defaultdict(int)
    txt_admin2 = baixar_com_fallback(GEONAMES_URLS["admin2"]).decode("utf-8", errors="replace")
    for linha in txt_admin2.splitlines():
        partes = linha.split("\t")
        if len(partes) >= 2:
            cod = partes[0].strip()
            nomes_admin2[cod] = partes[1].strip()
            iso_c = cod.split(".", 1)[0].upper()
            if len(iso_c) == 2:
                total_adm2_oficiais_por_iso[iso_c] += 1

    zip_raw = baixar_com_fallback(GEONAMES_URLS["cities500"], timeout=120)
    if not zip_raw or zip_raw[:2] != b"PK":
        raise RuntimeError("Falha ao baixar cities500.zip do GeoNames.")

    sedes_gn = []
    cidades_por_cod2 = defaultdict(list)
    qtd_ppla2_por_iso = defaultdict(int)
    qtd_ppla3_por_iso = defaultdict(int)
    qtd_ppla4_por_iso = defaultdict(int)
    cidades_reais_por_iso = defaultdict(int)

    with zipfile.ZipFile(io.BytesIO(zip_raw)) as zf:
        txt_nome = next(n for n in zf.namelist() if n.endswith(".txt"))
        with zf.open(txt_nome) as f_txt:
            leitor = csv.reader(io.TextIOWrapper(f_txt, encoding="utf-8", errors="replace"), delimiter="\t")
            for row in leitor:
                if len(row) < 15:
                    continue
                fcode = row[7].strip()
                iso = row[8].strip().upper()
                adm1 = row[10].strip()
                adm2 = row[11].strip()
                adm3 = row[12].strip()

                if iso:
                    if fcode == "PPLA2":
                        qtd_ppla2_por_iso[iso] += 1
                    elif fcode == "PPLA3":
                        qtd_ppla3_por_iso[iso] += 1
                    elif fcode == "PPLA4":
                        qtd_ppla4_por_iso[iso] += 1

                    if fcode.startswith("PPL") and fcode != "PPLX":
                        cidades_reais_por_iso[iso] += 1

                if not (fcode in ("PPLC", "PPLA", "PPLA2", "PPLA3") or (fcode == "PPL" and adm1 and adm2)):
                    continue

                try:
                    lat = round(float(row[4]), 5)
                    lng = round(float(row[5]), 5)
                    pop = int(row[14] or 0)
                except Exception:
                    continue
                nome_cidade = row[1].strip()
                cod1 = f"{iso}.{adm1}"
                cod2 = f"{iso}.{adm1}.{adm2}"
                registro = {
                    "nome": nome_cidade,
                    "fcode": fcode,
                    "iso": iso,
                    "adm1": adm1,
                    "adm2": adm2,
                    "adm3": adm3,
                    "cod1": cod1,
                    "cod2": cod2,
                    "regiao_adm1": nomes_admin1.get(cod1, ""),
                    "regiao_adm2": nomes_admin2.get(cod2, ""),
                    "lat": lat,
                    "lng": lng,
                    "pop": pop,
                }
                if fcode in ("PPLC", "PPLA", "PPLA2", "PPLA3"):
                    sedes_gn.append(registro)
                if adm1 and adm2 and fcode != "PPLX":
                    cidades_por_cod2[cod2].append(registro)

    # Mantém a regra exata da v57.0 e inclui países onde o total de cidades reais (sem PPLX)
    # é pelo menos ~2x o total de divisões ADM2 do país (cobre Argentina ~2.2 cidades/ADM2 sem ativar Brasil ~1.17)
    adm2_eh_supramunicipal = {}
    adm3_eh_supramunicipal = {}
    for iso in isos_todos:
        base_adm2 = max(total_adm2_oficiais_por_iso[iso], qtd_ppla2_por_iso[iso], 1)
        razao_cidades_adm2 = (cidades_reais_por_iso[iso] / base_adm2) if total_adm2_oficiais_por_iso[iso] >= 10 else 0.0
        adm2_eh_supramunicipal[iso] = (
            (qtd_ppla3_por_iso[iso] >= 5)
            or (qtd_ppla4_por_iso[iso] >= 5)
            or (razao_cidades_adm2 >= 1.95)
        )
        adm3_eh_supramunicipal[iso] = (qtd_ppla4_por_iso[iso] >= 5)

    print(f"GeoNames carregado: {len(sedes_gn)} sedes administrativas (PPLC/PPLA/PPLA2/PPLA3).", flush=True)
    if len(sedes_gn) < 1000:
        raise RuntimeError("Quantidade insuficiente de sedes administrativas retornadas pelo GeoNames.")

    return sorted(set(isos_todos)), pais_gn_por_iso, sedes_gn, cidades_por_cod2, adm2_eh_supramunicipal, adm3_eh_supramunicipal


def executar():
    isos_todos, pais_gn_por_iso, sedes_gn, cidades_por_cod2, adm2_eh_supramunicipal, adm3_eh_supramunicipal = carregar_geonames_completo()
    wd_n0, wd_n1, pais_nome_wd = carregar_wikidata_n0_n1(isos_todos)

    def nome_pais_oficial(iso):
        return pais_nome_wd.get(iso) or pais_gn_por_iso.get(iso) or iso

    candidatos_brutos = []
    isos_com_n0 = set()
    n1_por_iso = defaultdict(list)

    # 1) Nível 0 (Bolinha Azul) — Wikidata + GeoNames PPLC
    for item in wd_n0:
        iso = item["iso"]
        isos_com_n0.add(iso)
        candidatos_brutos.append({
            "iso": iso,
            "nome": item["nome"],
            "regiao": nome_pais_oficial(iso),
            "pais": nome_pais_oficial(iso),
            "nivel": 0,
            "capital": 1,
            "fonte": "wikidata",
            "lng": item["lng"],
            "lat": item["lat"],
        })

    for c in sorted(sedes_gn, key=lambda x: -x["pop"]):
        iso = c["iso"]
        if c["fcode"] == "PPLC" and iso and iso not in isos_com_n0:
            isos_com_n0.add(iso)
            candidatos_brutos.append({
                "iso": iso,
                "nome": c["nome"],
                "regiao": nome_pais_oficial(iso),
                "pais": nome_pais_oficial(iso),
                "nivel": 0,
                "capital": 1,
                "fonte": "geonames_pplc",
                "lng": c["lng"],
                "lat": c["lat"],
            })

# 2) Nível 1 (Bolinha Vermelha) — Suplemento oficial recente + Wikidata + GeoNames PPLA
    suplemento_n1_recentes = [
        ("BJ", "Benim", "Atlântico", "Allada", 6.6655, 2.1514),
        ("AO", "Angola", "Cuando", "Mavinga", -15.8333, 20.3500),
        ("AO", "Angola", "Cubango", "Menongue", -14.6585, 17.6910),
        ("AO", "Angola", "Moxico Leste", "Cazombo", -11.8833, 22.9000),
        ("AO", "Angola", "Icolo e Bengo", "Catete", -9.1167, 13.7000),
        ("CG", "República do Congo", "Pointe-Noire", "Pointe-Noire", -4.7761, 11.8635),
        ("DZ", "Argélia", "Bir El Ater", "Bir El Ater", 34.7449, 8.0602),
    ]
    for iso_s, pais_s, reg_s, cap_s, lat_s, lng_s in suplemento_n1_recentes:
        reg_norm = normalizar(reg_s)
        cap_norm = normalizar(cap_s)
        n1_por_iso[iso_s].append({
            "regiao_norm": reg_norm,
            "cap_norm": cap_norm,
            "lat": lat_s,
            "lng": lng_s,
        })
        candidatos_brutos.append({
            "iso": iso_s,
            "nome": cap_s,
            "regiao": reg_s,
            "pais": pais_s,
            "nivel": 1,
            "capital": 2,
            "fonte": "oficial_recente",
            "lng": lng_s,
            "lat": lat_s,
        })

    vistos_n1_wd = set()
    for item in wd_n1:
        iso = item["iso"]
        reg_norm = normalizar(item["regiao"])
        cap_norm = normalizar(item["nome"])
        chave = (iso, reg_norm, cap_norm)
        if chave in vistos_n1_wd:
            continue
        if any(r["regiao_norm"] == reg_norm for r in n1_por_iso[iso]):
            continue
        vistos_n1_wd.add(chave)
        n1_por_iso[iso].append({
            "regiao_norm": reg_norm,
            "cap_norm": cap_norm,
            "lat": item["lat"],
            "lng": item["lng"],
        })
        candidatos_brutos.append({
            "iso": iso,
            "nome": item["nome"],
            "regiao": item["regiao"],
            "pais": nome_pais_oficial(iso),
            "nivel": 1,
            "capital": 2,
            "fonte": "wikidata",
            "lng": item["lng"],
            "lat": item["lat"],
        })

    melhor_ppla_por_cod1 = {}
    for c in sedes_gn:
        if c["fcode"] != "PPLA" or not c["iso"] or not c["adm1"]:
            continue
        cod1 = c["cod1"]
        reg_nome = c["regiao_adm1"] or c["nome"]
        score = (1 if normalizar(c["nome"]) == normalizar(reg_nome) else 0, c["pop"])
        if cod1 not in melhor_ppla_por_cod1 or score > melhor_ppla_por_cod1[cod1][0]:
            melhor_ppla_por_cod1[cod1] = (score, c)

    for cod1, (_, c) in sorted(melhor_ppla_por_cod1.items()):
        iso = c["iso"]
        reg_nome = c["regiao_adm1"] or c["nome"]
        reg_norm = normalizar(reg_nome)
        cap_norm = normalizar(c["nome"])

        ja_existe = any(
            reg_exist["regiao_norm"] == reg_norm
            or reg_exist["cap_norm"] == cap_norm
            or (reg_norm and reg_exist["regiao_norm"] and (reg_norm in reg_exist["regiao_norm"] or reg_exist["regiao_norm"] in reg_norm))
            or distancia_km(reg_exist["lat"], reg_exist["lng"], c["lat"], c["lng"]) < 45.0
            for reg_exist in n1_por_iso[iso]
        )
        if ja_existe:
            continue

        n1_por_iso[iso].append({
            "regiao_norm": reg_norm,
            "cap_norm": cap_norm,
            "lat": c["lat"],
            "lng": c["lng"],
        })
        candidatos_brutos.append({
            "iso": iso,
            "nome": c["nome"],
            "regiao": reg_nome,
            "pais": nome_pais_oficial(iso),
            "nivel": 1,
            "capital": 2,
            "fonte": "geonames_ppla",
            "lng": c["lng"],
            "lat": c["lat"],
        })

    # 3) Nível 2 (Bolinha Laranja) — PPLA2 + sede principal de ADM2 quando supramunicipal
    melhor_ppla2_por_cod2 = {}
    for cod2, lista_c in cidades_por_cod2.items():
        iso = cod2.split(".", 1)[0]
        if not adm2_eh_supramunicipal.get(iso, False):
            continue
        for c in lista_c:
            reg2_nome = c["regiao_adm2"] or c["nome"]
            eh_sede = 1 if c["fcode"] in ("PPLA2", "PPLA") else 0
            mesmo_nome = 1 if normalizar(c["nome"]) == normalizar(reg2_nome) else 0
            score = (mesmo_nome, eh_sede, c["pop"])
            if cod2 not in melhor_ppla2_por_cod2 or score > melhor_ppla2_por_cod2[cod2][0]:
                melhor_ppla2_por_cod2[cod2] = (score, c)

    # Garante sedes comunais/departamentais onde a cidade homônima foi rebaixada de Nível 1 (ex.: Ouidah no Benim)
    suplemento_n2_sedes = [
        ("BJ", "Benim", "Ouidah", "Ouidah", 6.3631, 2.0851),
    ]
    for iso_2, pais_2, reg_2, cap_2, lat_2, lng_2 in suplemento_n2_sedes:
        # Remove eventual sede secundária errada dentro da mesma comuna (ex.: Pahou a ~14 km de Ouidah)
        chaves_remover = [
            k for k, (_, item_c) in melhor_ppla2_por_cod2.items()
            if item_c["iso"] == iso_2 and (
                normalizar(item_c["regiao_adm2"]) == normalizar(reg_2)
                or distancia_km(item_c["lat"], item_c["lng"], lat_2, lng_2) < 20.0
            )
        ]
        for k in chaves_remover:
            del melhor_ppla2_por_cod2[k]

        candidatos_brutos.append({
            "iso": iso_2,
            "nome": cap_2,
            "regiao": reg_2,
            "pais": pais_2,
            "nivel": 2,
            "capital": 3,
            "fonte": "oficial_n2",
            "lng": lng_2,
            "lat": lat_2,
        })

    for cod2, (_, c) in sorted(melhor_ppla2_por_cod2.items()):
        iso = c["iso"]
        reg2_nome = c["regiao_adm2"] or c["nome"]
        candidatos_brutos.append({
            "iso": iso,
            "nome": c["nome"],
            "regiao": reg2_nome,
            "pais": nome_pais_oficial(iso),
            "nivel": 2,
            "capital": 3,
            "fonte": "geonames_ppla2",
            "lng": c["lng"],
            "lat": c["lat"],
        })

    # 4) Nível 3 (Bolinha Amarela) — PPLA3 quando o país possui 4 níveis reais (ex.: França)
    melhor_ppla3_por_cod3 = {}
    for c in sedes_gn:
        if c["fcode"] != "PPLA3" or not c["iso"] or not c["adm1"]:
            continue
        if not adm3_eh_supramunicipal.get(c["iso"], False):
            continue
        cod3 = f"{c['cod2']}.{c['adm3']}" if c["adm3"] else f"{c['cod2']}.{normalizar(c['nome'])}"
        score = (c["pop"],)
        if cod3 not in melhor_ppla3_por_cod3 or score > melhor_ppla3_por_cod3[cod3][0]:
            melhor_ppla3_por_cod3[cod3] = (score, c)

    for cod3, (_, c) in sorted(melhor_ppla3_por_cod3.items()):
        iso = c["iso"]
        candidatos_brutos.append({
            "iso": iso,
            "nome": c["nome"],
            "regiao": c["nome"],
            "pais": nome_pais_oficial(iso),
            "nivel": 3,
            "capital": 4,
            "fonte": "geonames_ppla3",
            "lng": c["lng"],
            "lat": c["lat"],
        })

    # 5) Prevalência hierárquica estrita: Azul (0) > Vermelho (1) > Laranja (2) > Amarelo (3)
    candidatos_brutos.sort(key=lambda item: item["nivel"])
    capitais_aprovadas = []
    capitais_features = []

    for item in candidatos_brutos:
        nome_norm = normalizar(item["nome"])
        duplicada_superior = False
        for sup in capitais_aprovadas:
            if sup["iso"] == item["iso"] and sup["nome_norm"] == nome_norm and distancia_km(sup["lat"], sup["lng"], item["lat"], item["lng"]) < 40.0:
                duplicada_superior = True
                break
            if distancia_km(sup["lat"], sup["lng"], item["lat"], item["lng"]) < 12.0:
                duplicada_superior = True
                break

        if duplicada_superior:
            continue

        capitais_aprovadas.append({
            "iso": item["iso"],
            "nome_norm": nome_norm,
            "lat": item["lat"],
            "lng": item["lng"],
            "nivel": item["nivel"],
        })
        capitais_features.append({
            "type": "Feature",
            "properties": {
                "id": f"cap_n{item['nivel']}_{len(capitais_features)}",
                "nome": item["nome"],
                "regiao": item["regiao"],
                "pais": item["pais"],
                "nivel": item["nivel"],
                "capital": item["capital"],
                "fonte": item["fonte"],
            },
            "geometry": {"type": "Point", "coordinates": [item["lng"], item["lat"]]},
        })

    with open(ARQUIVO_CAPITAIS_SAIDA, "w", encoding="utf-8") as f_cap:
        json.dump({"type": "FeatureCollection", "features": capitais_features}, f_cap, ensure_ascii=False, separators=(",", ":"))

    resumo = {n: sum(1 for f in capitais_features if f["properties"]["nivel"] == n) for n in (0, 1, 2, 3)}
    print(f"Concluído: {len(capitais_features)} capitais únicas salvas em {ARQUIVO_CAPITAIS_SAIDA} {resumo}.", flush=True)


if __name__ == "__main__":
    executar()
