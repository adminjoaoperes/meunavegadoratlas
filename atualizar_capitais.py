import io
import json
import math
import os
import re
import unicodedata
import urllib.parse
import urllib.request
import zipfile
from collections import defaultdict

URL_GEONAMES = "https://download.geonames.org/export/dump/allCountries.zip"
URL_WIKIDATA_SPARQL = "https://query.wikidata.org/sparql"
ARQUIVO_CACHE_TRIANGULACAO = "_triangulacao_adm1.json"
ARQUIVO_SAIDA = "capitais.geojson"


def normalizar_nome(texto):
    if not texto:
        return ""
    texto = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    texto = re.sub(r"\s*\([^)]*\)", "", texto)
    return re.sub(r"[^a-z0-9]", "", texto.lower()).replace("k", "c").replace("y", "i")


def distancia_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def baixar_capitais_nacionais_wikidata():
    """Garante 100% das capitais nacionais oficiais (inclusive múltiplas como Bolívia e África do Sul)."""
    capitais_wd = []
    query = """
    SELECT DISTINCT ?iso ?capLabel ?capCoord WHERE {
      ?country wdt:P297 ?iso .
      ?country wdt:P36 ?cap .
      ?cap wdt:P625 ?capCoord .
      FILTER NOT EXISTS { ?country wdt:P31 wd:Q3024240 }
      SERVICE wikibase:label { bd:serviceParam wikibase:language "pt,pt-br,en,es,fr". }
    }
    """
    url = URL_WIKIDATA_SPARQL + "?format=json&query=" + urllib.parse.quote(query)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "AtlasMundialSeculoXXI/6.3 (https://github.com/adminjoaoperes/meunavegadoratlas)",
            "Accept": "application/sparql-results+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            dados = json.loads(resp.read().decode("utf-8"))
        for b in dados.get("results", {}).get("bindings", []):
            iso = b.get("iso", {}).get("value", "").upper()
            cap_lbl = b.get("capLabel", {}).get("value", "")
            cap_coord = b.get("capCoord", {}).get("value", "")
            m = re.match(r"Point\(([-\d.]+)\s+([-\d.]+)\)", cap_coord)
            if iso and cap_lbl and not cap_lbl.startswith("Q") and m:
                capitais_wd.append({
                    "iso": iso,
                    "nome": cap_lbl,
                    "lng": round(float(m.group(1)), 5),
                    "lat": round(float(m.group(2)), 5),
                })
    except Exception as e:
        print(f"Aviso capitais nacionais Wikidata: {e}")
    print(f"Wikidata: {len(capitais_wd)} registros de capitais nacionais carregados.")
    return capitais_wd


def gerar_geojson():
    capitais_wd_nacionais = baixar_capitais_nacionais_wikidata()

    registros_osm = []
    if os.path.exists(ARQUIVO_CACHE_TRIANGULACAO):
        with open(ARQUIVO_CACHE_TRIANGULACAO, "r", encoding="utf-8") as f_cache:
            registros_osm = json.load(f_cache)
    print(f"Carregadas {len(registros_osm)} divisões trancadas por polígono.")

    print("Baixando base completa do GeoNames (allCountries)...")
    req = urllib.request.Request(
        URL_GEONAMES, headers={"User-Agent": "AtlasMundialSeculoXXI/6.3"}
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        dados_zip = resp.read()

    contagem_admin = defaultdict(lambda: defaultdict(int))
    contagem_sedes = defaultdict(lambda: defaultdict(int))
    adm2_nomes_por_pais = defaultdict(list)
    sedes_nacionais_gn = []
    sedes_estaduais_gn = []
    sedes_locais_gn = []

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

                if feature_class == "A":
                    if feature_code in ("PCLI", "PCLIX", "PCLS", "PCLD", "TERR", "ADM1", "ADM2", "ADM3", "ADM4"):
                        contagem_admin[pais_iso][feature_code] += 1
                    if feature_code == "ADM2":
                        adm2_nomes_por_pais[pais_iso].append(colunas[2] or colunas[1])
                    continue

                if feature_class != "P":
                    continue

                if feature_code in ("PPLC", "PPLA", "PPLA2", "PPLA3", "PPLA4"):
                    contagem_sedes[pais_iso][feature_code] += 1

                if feature_code == "PPLC":
                    sedes_nacionais_gn.append((
                        colunas[0],
                        colunas[1],
                        colunas[2],
                        round(float(colunas[4]), 5),
                        round(float(colunas[5]), 5),
                        pais_iso,
                        colunas[10],
                        int(colunas[14] or 0),
                    ))
                elif feature_code == "PPLA":
                    sedes_estaduais_gn.append((
                        colunas[0],
                        colunas[1],
                        colunas[2],
                        round(float(colunas[4]), 5),
                        round(float(colunas[5]), 5),
                        pais_iso,
                        colunas[10],
                        int(colunas[14] or 0),
                    ))
                elif feature_code in ("PPLA2", "PPLA3"):
                    sedes_locais_gn.append((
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
    nacionais_por_pais = defaultdict(list)
    todas_nacionais = []
    estaduais_por_pais = defaultdict(list)
    poligonos_com_capital = set()

    def ja_existe_no_pais(lista_pais, lat, lng, raio_km=6.0):
        return any(distancia_km(lat, lng, plat, plng) < raio_km for plat, plng in lista_pais)

    # 1A. Capitais Nacionais via GeoNames (PPLC) — deduplica apenas dentro do MESMO país
    sedes_nacionais_gn.sort(key=lambda x: -x[7])
    for gid, nome, nome_ascii, lat, lng, pais_iso, adm1, pop in sedes_nacionais_gn:
        if ja_existe_no_pais(nacionais_por_pais[pais_iso], lat, lng, 6.0):
            continue
        nacionais_por_pais[pais_iso].append((lat, lng))
        todas_nacionais.append((pais_iso, lat, lng))
        features.append({
            "type": "Feature",
            "properties": {
                "id": gid,
                "nome": nome,
                "pais": pais_iso,
                "nivel": 0,
                "capital": 1,
                "pop": max(pop, 500000),
            },
            "geometry": {"type": "Point", "coordinates": [lng, lat]},
        })

    # 1B. Completa TODAS as capitais nacionais faltantes ou múltiplas via Wikidata (P36)
    for idx_w, cap_w in enumerate(capitais_wd_nacionais):
        pais_iso = cap_w["iso"]
        lat, lng = cap_w["lat"], cap_w["lng"]
        if ja_existe_no_pais(nacionais_por_pais[pais_iso], lat, lng, 8.0):
            continue
        nacionais_por_pais[pais_iso].append((lat, lng))
        todas_nacionais.append((pais_iso, lat, lng))
        features.append({
            "type": "Feature",
            "properties": {
                "id": f"wd_cap0_{pais_iso}_{idx_w}",
                "nome": cap_w["nome"],
                "pais": pais_iso,
                "nivel": 0,
                "capital": 1,
                "pop": 500000,
            },
            "geometry": {"type": "Point", "coordinates": [lng, lat]},
        })

    print(f"Total de capitais nacionais (Nível 0): {len(todas_nacionais)} em {len(nacionais_por_pais)} países/territórios.")

    # 2. Capitais de Nível 1 trianguladas (OSM + Wikidata + grade ADM1)
    registros_ordenados = sorted(
        registros_osm,
        key=lambda r: (-len(r.get("capitais", [])), str(r.get("osm_id", ""))),
    )

    for reg in registros_ordenados:
        pais_iso = reg.get("iso", "")
        poly_idx = reg.get("poly_idx")
        if not pais_iso:
            continue

        if poly_idx is not None and poly_idx in poligonos_com_capital:
            continue

        lista_caps = reg.get("capitais") or []
        if not lista_caps and reg.get("cap_lat") is not None:
            lista_caps = [{"nome": reg.get("cap_nome", ""), "lat": reg["cap_lat"], "lng": reg["cap_lng"]}]

        if not lista_caps:
            continue

        for idx_c, cap in enumerate(lista_caps):
            cap_nome = cap.get("nome", "").strip()
            cap_lat = cap.get("lat")
            cap_lng = cap.get("lng")
            if not cap_nome or cap_lat is None or cap_lng is None:
                continue

            if ja_existe_no_pais(nacionais_por_pais[pais_iso], cap_lat, cap_lng, 8.0):
                continue
            if ja_existe_no_pais(estaduais_por_pais[pais_iso], cap_lat, cap_lng, 8.0):
                continue

            estaduais_por_pais[pais_iso].append((cap_lat, cap_lng))
            features.append({
                "type": "Feature",
                "properties": {
                    "id": f"cap_{reg['osm_id']}_{idx_c}",
                    "nome": cap_nome,
                    "pais": pais_iso,
                    "nivel": 1,
                    "capital": 2,
                    "pop": 100000 - idx_c,
                },
                "geometry": {"type": "Point", "coordinates": [cap_lng, cap_lat]},
            })

        if poly_idx is not None:
            poligonos_com_capital.add(poly_idx)

    # 3. Complemento GARANTIDO GeoNames PPLA para TODAS as capitais estaduais/provinciais faltantes
    sedes_estaduais_gn.sort(key=lambda x: -x[7])
    for gid, nome, nome_ascii, lat, lng, pais_iso, adm1, pop in sedes_estaduais_gn:
        if ja_existe_no_pais(nacionais_por_pais[pais_iso], lat, lng, 8.0):
            continue
        if ja_existe_no_pais(estaduais_por_pais[pais_iso], lat, lng, 8.0):
            continue

        estaduais_por_pais[pais_iso].append((lat, lng))
        features.append({
            "type": "Feature",
            "properties": {
                "id": gid,
                "nome": nome,
                "pais": pais_iso,
                "nivel": 1,
                "capital": 2,
                "pop": max(pop, 50000),
            },
            "geometry": {"type": "Point", "coordinates": [lng, lat]},
        })

    # 4. Capitais de Nível 2 (PPLA2 / PPLA3 em países PULA_ADM2_USA_ADM3) — sem corte de população (garante Putre/Chile)
    sedes_locais_gn.sort(key=lambda x: -x[10])
    nivel2_por_pais = defaultdict(list)
    chaves_n2_trancadas = set()

    for gid, nome, nome_ascii, lat, lng, fcode, pais_iso, adm1, adm2, adm3, pop in sedes_locais_gn:
        modo = estrutura_pais.get(pais_iso, "APENAS_ADM1")
        eh_nivel_2 = (fcode == "PPLA2" and modo != "PULA_ADM2_USA_ADM3") or (
            fcode == "PPLA3" and modo == "PULA_ADM2_USA_ADM3"
        )
        if not eh_nivel_2:
            continue
        chave_n2 = (pais_iso, adm1, adm2, adm3 if fcode == "PPLA3" else "")
        if chave_n2 in chaves_n2_trancadas:
            continue
        if ja_existe_no_pais(nacionais_por_pais[pais_iso], lat, lng, 6.0):
            continue
        if ja_existe_no_pais(estaduais_por_pais[pais_iso], lat, lng, 6.0):
            continue
        if ja_existe_no_pais(nivel2_por_pais[pais_iso], lat, lng, 6.0):
            continue

        chaves_n2_trancadas.add(chave_n2)
        nivel2_por_pais[pais_iso].append((lat, lng))
        features.append({
            "type": "Feature",
            "properties": {
                "id": gid,
                "nome": nome,
                "pais": pais_iso,
                "nivel": 2,
                "capital": 3,
                "pop": pop,
            },
            "geometry": {"type": "Point", "coordinates": [lng, lat]},
        })

    # 5. Capitais de Nível 3 (PPLA3) nos países com divisões de Nível 3
    nivel3_por_pais = defaultdict(list)
    chaves_n3_trancadas = set()

    for gid, nome, nome_ascii, lat, lng, fcode, pais_iso, adm1, adm2, adm3, pop in sedes_locais_gn:
        if fcode != "PPLA3":
            continue
        c = contagem_admin[pais_iso]
        modo = estrutura_pais.get(pais_iso, "APENAS_ADM1")
        if not (modo == "USA_ADM2" and c["ADM3"] <= 1500 and contagem_sedes[pais_iso]["PPLA3"] >= 10):
            continue

        chave_n3 = (pais_iso, adm1, adm2, adm3)
        if chave_n3 in chaves_n3_trancadas:
            continue
        if ja_existe_no_pais(nacionais_por_pais[pais_iso], lat, lng, 4.0):
            continue
        if ja_existe_no_pais(estaduais_por_pais[pais_iso], lat, lng, 4.0):
            continue
        if ja_existe_no_pais(nivel2_por_pais[pais_iso], lat, lng, 4.0):
            continue
        if ja_existe_no_pais(nivel3_por_pais[pais_iso], lat, lng, 4.0):
            continue

        chaves_n3_trancadas.add(chave_n3)
        nivel3_por_pais[pais_iso].append((lat, lng))
        features.append({
            "type": "Feature",
            "properties": {
                "id": gid,
                "nome": nome,
                "pais": pais_iso,
                "nivel": 3,
                "capital": 4,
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

    print(f"Concluído: {len(features)} capitais salvas em {ARQUIVO_SAIDA}.")


if __name__ == "__main__":
    gerar_geojson()