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
    texto = re.sub(
        r"^(Wilaya|Provincia|Estado|Region|Prefecture|Oblast|Distrito|Departement|Department|Cercle|Governorate|Gouvernorat)\s+(de|del|do|da|des|du|of|d')?\s*",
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
    limpo = re.sub(r"[^a-z0-9]", "", texto.lower())
    # Equivalência fonética c/k (ex: M'banza Congo <-> Mbanza-Kongo)
    return limpo.replace("k", "c")


def distancia_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def existe_capital_proxima(features, pais_iso, lat, lng, nivel, raio_km=15.0):
    for f in features:
        if f["properties"]["pais"] == pais_iso and f["properties"]["nivel"] == nivel:
            flon, flat = f["geometry"]["coordinates"]
            if distancia_km(lat, lng, flat, flon) < raio_km:
                return True
    return False


def ancorar_em_cidade_real(pais_iso, nome_busca, lat, lng, cidades_por_pais, exigir_sede=False):
    """
    Ancora a capital em uma cidade habitada real (feature_class P) do GeoNames.
    Quando exigir_sede=True, considera apenas sedes administrativas (PPLC/PPLA/PPLA2/PPLA3)
    para jamais cair em vilarejos aleatórios perto do centroide de um estado.
    """
    candidatas = cidades_por_pais.get(pais_iso, [])
    if not candidatas:
        return nome_busca, lat, lng, None, 10000

    nm_alvo = normalizar_nome(nome_busca)
    melhor_homonima = None
    melhor_score_homonima = None

    prioridade_sede = {"PPLC": 0, "PPLA": 1, "PPLA2": 2, "PPLA3": 3, "PPLA4": 4, "PPL": 5}
    sedes_validas = ("PPLC", "PPLA", "PPLA2", "PPLA3")

    for c in candidatas:
        if exigir_sede and c[5] not in sedes_validas:
            continue
        if nm_alvo and (normalizar_nome(c[1]) == nm_alvo or normalizar_nome(c[2]) == nm_alvo):
            dist = distancia_km(lat, lng, c[3], c[4]) if (lat is not None and lng is not None) else 0.0
            if lat is not None and lng is not None and dist >= 220.0:
                continue
            score = (prioridade_sede.get(c[5], 9), -c[10], dist)
            if melhor_score_homonima is None or score < melhor_score_homonima:
                melhor_score_homonima = score
                melhor_homonima = c

    if melhor_homonima:
        return melhor_homonima[1], melhor_homonima[3], melhor_homonima[4], melhor_homonima[0], melhor_homonima[10]

    if lat is not None and lng is not None:
        melhor_proxima = None
        melhor_dist_prox = 30.0
        for c in candidatas:
            if exigir_sede and c[5] not in sedes_validas:
                continue
            d = distancia_km(lat, lng, c[3], c[4])
            if d < melhor_dist_prox:
                melhor_dist_prox = d
                melhor_proxima = c

        if melhor_proxima:
            return melhor_proxima[1], melhor_proxima[3], melhor_proxima[4], melhor_proxima[0], melhor_proxima[10]

    if exigir_sede:
        return None, None, None, None, 0

    return nome_busca, lat, lng, None, 10000


def gerar_geojson():
    registros_osm = []
    if os.path.exists(ARQUIVO_CACHE_TRIANGULACAO):
        with open(ARQUIVO_CACHE_TRIANGULACAO, "r", encoding="utf-8") as f_cache:
            registros_osm = json.load(f_cache)
        print(f"Carregadas {len(registros_osm)} divisões trianguladas (OSM + Wikidata).")
    else:
        print("Aviso: _triangulacao_adm1.json não encontrado; execute atualizar_rotulos.py antes.")

    print("Baixando base completa do GeoNames (allCountries)...")
    req = urllib.request.Request(
        URL_GEONAMES, headers={"User-Agent": "AtlasMundialSeculoXXI/3.2"}
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        dados_zip = resp.read()

    contagem_sedes = defaultdict(lambda: defaultdict(int))
    contagem_admin = defaultdict(lambda: defaultdict(int))
    pop_pais = defaultdict(int)
    adm2_nomes_por_pais = defaultdict(list)
    nomes_adm1_por_chave = {}
    nomes_adm1_normalizados = set()
    cidades_brutas = []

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
                    if feature_code in ("PCLI", "PCLIX", "PCLS", "PCLD", "TERR"):
                        pop_pais[pais_iso] = max(pop_pais[pais_iso], int(colunas[14] or 0))
                    if feature_code in ("PCLI", "PCLIX", "PCLS", "PCLD", "TERR", "ADM1", "ADM2", "ADM3", "ADM4"):
                        contagem_admin[pais_iso][feature_code] += 1
                    if feature_code == "ADM2":
                        adm2_nomes_por_pais[pais_iso].append(colunas[2] or colunas[1])
                    if feature_code == "ADM1" and colunas[10]:
                        nomes_adm1_por_chave[(pais_iso, colunas[10])] = (colunas[1], colunas[2])
                        nm_norm = normalizar_nome(colunas[2] or colunas[1])
                        if nm_norm:
                            nomes_adm1_normalizados.add((pais_iso, nm_norm))
                    continue

                if feature_class == "P":
                    if feature_code in ("PPLC", "PPLA", "PPLA2", "PPLA3", "PPLA4"):
                        contagem_sedes[pais_iso][feature_code] += 1
                    if feature_code in ("PPLC", "PPLA", "PPLA2", "PPLA3", "PPL", "PPLA4"):
                        pop = int(colunas[14] or 0)
                        cidades_brutas.append((
                            colunas[0],
                            colunas[1],
                            colunas[2],
                            round(float(colunas[4]), 5),
                            round(float(colunas[5]), 5),
                            feature_code,
                            pais_iso,
                            colunas[10],  # admin1_code
                            colunas[11],  # admin2_code
                            colunas[12],  # admin3_code
                            pop,
                        ))

    cidades_por_pais = defaultdict(list)
    for item in cidades_brutas:
        cidades_por_pais[item[6]].append(item)

    cidades = []
    for item in cidades_brutas:
        fcode, pais_iso, pop = item[5], item[6], item[10]
        nm_norm = normalizar_nome(item[2] or item[1])
        if (
            fcode in ("PPLC", "PPLA", "PPLA2", "PPLA3")
            or pop >= 2000
            or (pais_iso, nm_norm) in nomes_adm1_normalizados
        ):
            cidades.append(item)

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

    prioridade_fcode = {"PPLC": 0, "PPLA": 1, "PPLA2": 2, "PPLA3": 3, "PPLA4": 4, "PPL": 5}
    cidades.sort(key=lambda x: (prioridade_fcode.get(x[5], 9), -x[10]))

    features = []
    vistas_gid = set()
    vistas_divisao = set()
    adm1_com_capital = set()
    adm1_nome_com_capital = set()
    capitais_nivel1_vistas = set()

    # 1. Capitais Nacionais (Nível 0) e de Territórios Especiais (Nível 4)
    pplc_por_pais = {}
    for gid, nome, nome_ascii, lat, lng, fcode, pais_iso, adm1, adm2, adm3, pop in cidades:
        c = contagem_admin[pais_iso]
        eh_territorio_especial = (c["PCLS"] + c["PCLD"] + c["TERR"]) > 0 and (c["PCLI"] + c["PCLIX"]) == 0
        eh_micro_entidade = eh_territorio_especial or (c["ADM2"] == 0 and pop_pais[pais_iso] < 250000)

        if fcode == "PPLC" or (fcode == "PPLA" and eh_micro_entidade):
            if (0, pais_iso) in vistas_divisao:
                continue
            nivel = 4 if eh_territorio_especial else 0
            tipo = "Capital de Território / Região Especial" if eh_territorio_especial else "Capital Nacional"
            vistas_divisao.add((0, pais_iso))
            vistas_gid.add(gid)
            if fcode == "PPLC":
                pplc_por_pais[pais_iso] = (gid, adm1, lat, lng)
            if adm1:
                adm1_com_capital.add((pais_iso, adm1))
                n_orig, n_asc = nomes_adm1_por_chave.get((pais_iso, adm1), ("", ""))
                adm1_nome_com_capital.add((pais_iso, normalizar_nome(n_asc or n_orig)))

            features.append({
                "type": "Feature",
                "properties": {
                    "id": gid,
                    "nome": nome,
                    "pais": pais_iso,
                    "nivel": nivel,
                    "tipo": tipo,
                    "pop": pop,
                },
                "geometry": {"type": "Point", "coordinates": [lng, lat]},
            })

    # 2. Capitais de Nível 1 trianguladas (OSM Overpass + Wikidata + ancoragem em cidade GeoNames)
    registros_ordenados = sorted(
        registros_osm,
        key=lambda r: (0 if r.get("cap_lat") is not None else 1, r.get("osm_id", 0)),
    )

    for reg in registros_ordenados:
        pais_iso = reg["iso"]
        c = contagem_admin[pais_iso]
        eh_territorio_especial = (c["PCLS"] + c["PCLD"] + c["TERR"]) > 0 and (c["PCLI"] + c["PCLIX"]) == 0
        eh_micro_entidade = eh_territorio_especial or (c["ADM2"] == 0 and pop_pais[pais_iso] < 250000)
        if eh_micro_entidade:
            continue

        nm_admin_norm = normalizar_nome(reg["nome"])
        if not nm_admin_norm or (pais_iso, nm_admin_norm) in adm1_nome_com_capital:
            continue

        if reg.get("cap_lat") is not None and reg.get("cap_nome"):
            nome_final, lat_final, lng_final, gid_cidade, pop_final = ancorar_em_cidade_real(
                pais_iso, reg["cap_nome"], reg["cap_lat"], reg["cap_lng"], cidades_por_pais, exigir_sede=False
            )
        else:
            # Só ancora sem P36 se existir uma sede administrativa real homônima no GeoNames (nunca vilarejo genérico!)
            nome_final, lat_final, lng_final, gid_cidade, pop_final = ancorar_em_cidade_real(
                pais_iso, reg["nome"], reg["lat"], reg["lng"], cidades_por_pais, exigir_sede=True
            )

        if lat_final is None or lng_final is None:
            continue

        if pais_iso in pplc_por_pais:
            _, _, nat_lat, nat_lng = pplc_por_pais[pais_iso]
            if distancia_km(lat_final, lng_final, nat_lat, nat_lng) < 3.0:
                adm1_nome_com_capital.add((pais_iso, nm_admin_norm))
                continue

        nm_cap_norm = normalizar_nome(nome_final)
        if (gid_cidade and gid_cidade in vistas_gid) or (nm_cap_norm and (pais_iso, nm_cap_norm) in capitais_nivel1_vistas):
            adm1_nome_com_capital.add((pais_iso, nm_admin_norm))
            continue

        if existe_capital_proxima(features, pais_iso, lat_final, lng_final, 1, 12.0):
            adm1_nome_com_capital.add((pais_iso, nm_admin_norm))
            continue

        adm1_nome_com_capital.add((pais_iso, nm_admin_norm))
        if nm_cap_norm:
            capitais_nivel1_vistas.add((pais_iso, nm_cap_norm))
        if gid_cidade:
            vistas_gid.add(gid_cidade)

        features.append({
            "type": "Feature",
            "properties": {
                "id": gid_cidade or f"osm_{reg['osm_id']}",
                "nome": nome_final,
                "pais": pais_iso,
                "nivel": 1,
                "tipo": "Capital de Estado / Província / Região de nível 1",
                "pop": pop_final,
            },
            "geometry": {"type": "Point", "coordinates": [lng_final, lat_final]},
        })

    # 3. Complemento GeoNames para PPLA ainda faltantes (ex: M'banza Congo / Zaire) + Nível 2 e Nível 3
    for gid, nome, nome_ascii, lat, lng, fcode, pais_iso, adm1, adm2, adm3, pop in cidades:
        if gid in vistas_gid:
            continue

        c = contagem_admin[pais_iso]
        modo = estrutura_pais.get(pais_iso, "APENAS_ADM1")
        eh_territorio_especial = (c["PCLS"] + c["PCLD"] + c["TERR"]) > 0 and (c["PCLI"] + c["PCLIX"]) == 0
        eh_micro_entidade = eh_territorio_especial or (c["ADM2"] == 0 and pop_pais[pais_iso] < 250000)

        if fcode == "PPLA":
            if eh_micro_entidade:
                continue
            if pais_iso in pplc_por_pais and pplc_por_pais[pais_iso][1] == adm1:
                continue
            nome_adm1_orig, nome_adm1_ascii = nomes_adm1_por_chave.get((pais_iso, adm1), ("", ""))
            nm_adm1_norm = normalizar_nome(nome_adm1_ascii or nome_adm1_orig)
            nm_cap_norm = normalizar_nome(nome_ascii or nome)
            if (
                (pais_iso, adm1) in adm1_com_capital
                or (nm_adm1_norm and (pais_iso, nm_adm1_norm) in adm1_nome_com_capital)
                or (nm_cap_norm and (pais_iso, nm_cap_norm) in capitais_nivel1_vistas)
            ):
                continue
            # Bloqueia PPLA se já houver qualquer capital de Nível 1 a menos de 45 km (evita duplicar Uíge ou Ícolo e Bengo)
            if existe_capital_proxima(features, pais_iso, lat, lng, 1, 45.0):
                continue

            nivel, tipo = 1, "Capital de Estado / Província / Região de nível 1"
            chave_divisao = (1, pais_iso, adm1) if adm1 else (1, pais_iso, gid)
            if adm1:
                adm1_com_capital.add((pais_iso, adm1))
                if nm_adm1_norm:
                    adm1_nome_com_capital.add((pais_iso, nm_adm1_norm))
            if nm_cap_norm:
                capitais_nivel1_vistas.add((pais_iso, nm_cap_norm))

        elif fcode == "PPLA2":
            if eh_micro_entidade or modo != "USA_ADM2" or pop < 1000:
                continue
            if (pais_iso, normalizar_nome(nome_ascii or nome)) in nomes_adm1_normalizados:
                continue
            nivel, tipo = 2, "Capital Regional de nível 2"
            chave_divisao = (2, pais_iso, adm1, adm2) if adm2 else (2, pais_iso, gid)

        elif fcode == "PPLA3":
            if eh_micro_entidade or pop < 5000:
                continue
            if modo == "PULA_ADM2_USA_ADM3":
                nivel, tipo = 2, "Capital Regional de nível 2"
            elif (
                modo == "USA_ADM2"
                and c["ADM3"] <= 1500
                and contagem_sedes[pais_iso]["PPLA3"] >= 10
            ):
                nivel, tipo = 3, "Capital Regional de nível 3"
            else:
                continue
            chave_divisao = (nivel, pais_iso, adm1, adm2, adm3) if adm3 else (nivel, pais_iso, gid)

        else:
            continue

        if chave_divisao in vistas_divisao:
            continue

        vistas_gid.add(gid)
        vistas_divisao.add(chave_divisao)
        features.append({
            "type": "Feature",
            "properties": {
                "id": gid,
                "nome": nome,
                "pais": pais_iso,
                "nivel": nivel,
                "tipo": tipo,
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

    print(f"Concluído: {len(features)} capitais trianguladas salvas em {ARQUIVO_SAIDA}.")


if __name__ == "__main__":
    gerar_geojson()