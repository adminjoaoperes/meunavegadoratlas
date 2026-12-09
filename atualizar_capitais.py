import io
import json
import math
import os
import re
import unicodedata
import urllib.request
import zipfile
from collections import defaultdict

URL_GEONAMES = "https://download.geonames.org/export/dump/allCountries.zip"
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


def gerar_geojson():
    registros_osm = []
    if os.path.exists(ARQUIVO_CACHE_TRIANGULACAO):
        with open(ARQUIVO_CACHE_TRIANGULACAO, "r", encoding="utf-8") as f_cache:
            registros_osm = json.load(f_cache)
    print(f"Carregadas {len(registros_osm)} divisões trianguladas (OSM + Wikidata).")

    print("Baixando base completa do GeoNames (allCountries)...")
    req = urllib.request.Request(
        URL_GEONAMES, headers={"User-Agent": "AtlasMundialSeculoXXI/5.3"}
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        dados_zip = resp.read()

    contagem_admin = defaultdict(lambda: defaultdict(int))
    contagem_sedes = defaultdict(lambda: defaultdict(int))
    adm2_nomes_por_pais = defaultdict(list)
    pop_pais = defaultdict(int)
    sedes_nacionais = []
    sedes_estaduais = []
    sedes_locais = []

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
                    if feature_code in ("PCLI", "PCLIX", "PCLS", "PCLD", "TERR"):
                        pop_pais[pais_iso] = max(pop_pais[pais_iso], int(colunas[14] or 0))
                    if feature_code == "ADM2":
                        adm2_nomes_por_pais[pais_iso].append(colunas[2] or colunas[1])
                    continue

                if feature_class != "P":
                    continue

                if feature_code in ("PPLC", "PPLA", "PPLA2", "PPLA3", "PPLA4"):
                    contagem_sedes[pais_iso][feature_code] += 1

                if feature_code == "PPLC":
                    sedes_nacionais.append((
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
                    sedes_estaduais.append((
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
                    sedes_locais.append((
                        colunas[0],
                        colunas[1],
                        colunas[2],
                        round(float(colunas[4]), 5),
                        round(float(colunas[5]), 5),
                        feature_code,
                        pais_iso,
                        colunas[10],
                        colunas[11],
                        int(colunas[14] or 0),
                    ))

    # Espelha exatamente a classificação hierárquica do atualizar_rotulos.py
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
    coords_nacionais = []
    coords_estaduais = []

    # 1. Capitais Nacionais (PPLC + capitais administrativas duplas como La Paz na Bolívia)
    sedes_nacionais.sort(key=lambda x: -x[7])
    for gid, nome, nome_ascii, lat, lng, pais_iso, adm1, pop in sedes_nacionais:
        if any(distancia_km(lat, lng, clat, clng) < 12.0 for clat, clng in coords_nacionais):
            continue
        coords_nacionais.append((lat, lng))
        features.append({
            "type": "Feature",
            "properties": {
                "id": gid,
                "nome": nome,
                "pais": pais_iso,
                "nivel": 0,
                "capital": 1,
                "pop": pop,
            },
            "geometry": {"type": "Point", "coordinates": [lng, lat]},
        })

    for gid, nome, nome_ascii, lat, lng, pais_iso, adm1, pop in sedes_estaduais:
        if pais_iso == "BO" and normalizar_nome(nome_ascii or nome) == "lapaz":
            if not any(distancia_km(lat, lng, clat, clng) < 12.0 for clat, clng in coords_nacionais):
                coords_nacionais.append((lat, lng))
                features.append({
                    "type": "Feature",
                    "properties": {
                        "id": gid,
                        "nome": nome,
                        "pais": pais_iso,
                        "nivel": 0,
                        "capital": 1,
                        "pop": pop,
                    },
                    "geometry": {"type": "Point", "coordinates": [lng, lat]},
                })

    # 2. Capitais Estaduais / Provinciais / Departamentais trianguladas (Nível 1)
    registros_ordenados = sorted(
        registros_osm,
        key=lambda r: (0 if r.get("cap_lat") is not None else 1, str(r.get("osm_id", ""))),
    )

    for reg in registros_ordenados:
        cap_nome = reg.get("cap_nome", "").strip()
        cap_lat = reg.get("cap_lat")
        cap_lng = reg.get("cap_lng")
        pais_iso = reg.get("iso", "")
        if not cap_nome or cap_lat is None or cap_lng is None or not pais_iso:
            continue

        if any(distancia_km(cap_lat, cap_lng, clat, clng) < 15.0 for clat, clng in coords_nacionais):
            continue
        if any(distancia_km(cap_lat, cap_lng, elat, elng) < 15.0 for elat, elng in coords_estaduais):
            continue

        coords_estaduais.append((cap_lat, cap_lng))
        features.append({
            "type": "Feature",
            "properties": {
                "id": f"cap_{reg['osm_id']}",
                "nome": cap_nome,
                "pais": pais_iso,
                "nivel": 1,
                "capital": 2,
                "pop": 50000,
            },
            "geometry": {"type": "Point", "coordinates": [cap_lng, cap_lat]},
        })

    # 3. Complemento GeoNames PPLA para qualquer capital estadual/provincial faltante (Nível 1)
    sedes_estaduais.sort(key=lambda x: -x[7])
    for gid, nome, nome_ascii, lat, lng, pais_iso, adm1, pop in sedes_estaduais:
        c = contagem_admin[pais_iso]
        eh_territorio_especial = (c["PCLS"] + c["PCLD"] + c["TERR"]) > 0 and (c["PCLI"] + c["PCLIX"]) == 0
        eh_micro_entidade = eh_territorio_especial or (c["ADM2"] == 0 and pop_pais[pais_iso] < 250000)
        if eh_micro_entidade:
            continue

        if any(distancia_km(lat, lng, clat, clng) < 15.0 for clat, clng in coords_nacionais):
            continue
        if any(distancia_km(lat, lng, elat, elng) < 15.0 for elat, elng in coords_estaduais):
            continue

        coords_estaduais.append((lat, lng))
        features.append({
            "type": "Feature",
            "properties": {
                "id": gid,
                "nome": nome,
                "pais": pais_iso,
                "nivel": 1,
                "capital": 2,
                "pop": pop,
            },
            "geometry": {"type": "Point", "coordinates": [lng, lat]},
        })

    # 4. Capitais de Nível 2 (PPLA2 / PPLA3 em países PULA_ADM2_USA_ADM3) — sem filtro de população
    sedes_locais.sort(key=lambda x: -x[9])
    coords_nivel_2 = []
    for gid, nome, nome_ascii, lat, lng, fcode, pais_iso, adm1, adm2, pop in sedes_locais:
        modo = estrutura_pais.get(pais_iso, "APENAS_ADM1")
        eh_nivel_2 = (fcode == "PPLA2" and modo != "PULA_ADM2_USA_ADM3") or (
            fcode == "PPLA3" and modo == "PULA_ADM2_USA_ADM3"
        )
        if not eh_nivel_2:
            continue
        if any(distancia_km(lat, lng, clat, clng) < 10.0 for clat, clng in coords_nacionais):
            continue
        if any(distancia_km(lat, lng, elat, elng) < 10.0 for elat, elng in coords_estaduais):
            continue
        if any(distancia_km(lat, lng, llat, llng) < 10.0 for llat, llng in coords_nivel_2):
            continue

        coords_nivel_2.append((lat, lng))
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

    # 5. Capitais de Nível 3 (PPLA3) sincronizadas com os países que possuem rótulos de Nível 3
    coords_nivel_3 = []
    for gid, nome, nome_ascii, lat, lng, fcode, pais_iso, adm1, adm2, pop in sedes_locais:
        if fcode != "PPLA3":
            continue
        c = contagem_admin[pais_iso]
        modo = estrutura_pais.get(pais_iso, "APENAS_ADM1")
        if not (modo == "USA_ADM2" and c["ADM3"] <= 1500 and contagem_sedes[pais_iso]["PPLA3"] >= 10):
            continue

        if any(distancia_km(lat, lng, clat, clng) < 6.0 for clat, clng in coords_nacionais):
            continue
        if any(distancia_km(lat, lng, elat, elng) < 6.0 for elat, elng in coords_estaduais):
            continue
        if any(distancia_km(lat, lng, llat, llng) < 6.0 for llat, llng in coords_nivel_2):
            continue
        if any(distancia_km(lat, lng, mlat, mlng) < 6.0 for mlat, mlng in coords_nivel_3):
            continue

        coords_nivel_3.append((lat, lng))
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