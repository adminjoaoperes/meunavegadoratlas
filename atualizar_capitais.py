import io
import json
import math
import re
import time
import urllib.parse
import urllib.request
import zipfile
from collections import defaultdict

URL_GEONAMES = "https://download.geonames.org/export/dump/allCountries.zip"
URL_WIKIDATA_SPARQL = "https://query.wikidata.org/sparql"
ARQUIVO_SAIDA = "capitais.geojson"


def normalizar_nome(texto):
    if not texto:
        return ""
    texto = re.sub(r"\s*\([^)]*\)", "", texto)
    texto = re.sub(
        r"^(Wilaya|Provincia|Província|Estado|Región|Region|Prefecture|Oblast|Distrito|Département|Department|Cercle|Governorate|Gouvernorat)\s+(de|del|do|da|des|du|of|d')?\s*",
        "",
        texto,
        flags=re.IGNORECASE,
    )
    texto = re.sub(
        r"\s+(Province|Província|Provincia|State|Estado|Region|Região|Región|Prefecture|Oblast|District|Distrito|Department|Departamento|Département|Governorate)$",
        "",
        texto,
        flags=re.IGNORECASE,
    )
    return re.sub(r"[^a-z0-9]", "", texto.lower())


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


def consultar_wikidata_adm1_completo(lista_isos):
    """
    Busca em lotes no Wikidata todas as divisões administrativas atuais de 1º nível (P150)
    e suas capitais oficiais (P36) para garantir consistência 1-para-1 global.
    """
    resultados = []
    lista_ordenada = sorted(set(lista_isos))
    tamanho_lote = 45

    for i in range(0, len(lista_ordenada), tamanho_lote):
        lote = lista_ordenada[i : i + tamanho_lote]
        valores_iso = " ".join(f'"{iso}"' for iso in lote)
        query = f"""
        SELECT DISTINCT ?iso ?admin ?adminLabel ?adminCoord ?cap ?capLabel ?capCoord WHERE {{
          VALUES ?iso {{ {valores_iso} }}
          ?country wdt:P297 ?iso .
          ?country wdt:P31/wdt:P279* wd:Q6256 .
          ?country wdt:P150 ?admin .
          FILTER NOT EXISTS {{ ?admin wdt:P576 ?dissolved . }}
          FILTER NOT EXISTS {{ ?admin wdt:P31/wdt:P279* wd:Q15642541 . }}
          OPTIONAL {{ ?admin wdt:P625 ?adminCoord . }}
          OPTIONAL {{
            ?admin wdt:P36 ?cap .
            ?cap wdt:P625 ?capCoord .
          }}
          SERVICE wikibase:label {{ bd:serviceParam wikibase:language "pt,en,fr,es". }}
        }}
        """
        url = URL_WIKIDATA_SPARQL + "?format=json&query=" + urllib.parse.quote(query)
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "AtlasMundialSeculoXXI/2.0 (https://github.com/adminjoaoperes/meunavegadoratlas)",
                "Accept": "application/sparql-results+json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                dados = json.loads(resp.read().decode("utf-8"))
            for b in dados.get("results", {}).get("bindings", []):
                iso = b.get("iso", {}).get("value", "").upper()
                admin_uri = b.get("admin", {}).get("value", "")
                admin_qid = admin_uri.rsplit("/", 1)[-1] if admin_uri else ""
                admin_lbl = b.get("adminLabel", {}).get("value", "")
                cap_lbl = b.get("capLabel", {}).get("value", "")
                cap_coord = b.get("capCoord", {}).get("value", "")

                if not iso or not admin_qid or not admin_lbl or admin_lbl.startswith("Q"):
                    continue

                cap_lat, cap_lng = None, None
                m_cap = re.match(r"Point\(([-\d.]+)\s+([-\d.]+)\)", cap_coord)
                if m_cap and cap_lbl and not cap_lbl.startswith("Q"):
                    cap_lng = round(float(m_cap.group(1)), 5)
                    cap_lat = round(float(m_cap.group(2)), 5)

                resultados.append((iso, admin_qid, admin_lbl, cap_lbl, cap_lat, cap_lng))
        except Exception as e:
            print(f"Aviso lote Wikidata {i}: {e}")
        time.sleep(0.5)

    print(f"Wikidata retornou {len(resultados)} registros de divisões/capitais de Nível 1.")
    return resultados


def ancorar_em_cidade_real(pais_iso, cap_nome, lat, lng, cidades_por_pais):
    """
    Garante que a coordenada da capital aponte para uma cidade habitada real (feature_class P)
    e nunca para o centroide geométrico de uma região desértica.
    """
    candidatas = cidades_por_pais.get(pais_iso, [])
    if not candidatas:
        return cap_nome, lat, lng, None, 10000

    nm_alvo = normalizar_nome(cap_nome)
    melhor_homonima = None
    melhor_dist_homonima = 999999.0

    for c in candidatas:
        # c = (gid, nome, nome_ascii, clat, clng, fcode, pais_iso, adm1, adm2, adm3, pop)
        d = distancia_km(lat, lng, c[3], c[4])
        if nm_alvo and (normalizar_nome(c[1]) == nm_alvo or normalizar_nome(c[2]) == nm_alvo):
            if d < 120.0 and d < melhor_dist_homonima:
                melhor_dist_homonima = d
                melhor_homonima = c

    if melhor_homonima:
        return melhor_homonima[1], melhor_homonima[3], melhor_homonima[4], melhor_homonima[0], melhor_homonima[10]

    # Se não achou homônima exata, pega a sede/cidade real mais próxima dentro de 25 km
    melhor_proxima = None
    melhor_dist_prox = 25.0
    for c in candidatas:
        d = distancia_km(lat, lng, c[3], c[4])
        if d < melhor_dist_prox:
            melhor_dist_prox = d
            melhor_proxima = c

    if melhor_proxima:
        return melhor_proxima[1], melhor_proxima[3], melhor_proxima[4], melhor_proxima[0], melhor_proxima[10]

    return cap_nome, lat, lng, None, 10000


def gerar_geojson():
    print("Baixando base completa do GeoNames (allCountries)...")
    req = urllib.request.Request(
        URL_GEONAMES, headers={"User-Agent": "AtlasMundialSeculoXXI/2.0"}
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

    # 2. Espinha Dorsal Wikidata para Nível 1 (garante divisões atualizadas: Kouilou->Loango, Mali, Argélia, etc.)
    paises_soberanos = [
        iso for iso, c in contagem_admin.items()
        if (c["PCLI"] + c["PCLIX"]) > 0 and not (c["ADM2"] == 0 and pop_pais[iso] < 250000)
    ]
    wd_rows = consultar_wikidata_adm1_completo(paises_soberanos)
    wd_por_pais_qid = {}
    for iso, admin_qid, admin_lbl, cap_lbl, cap_lat, cap_lng in wd_rows:
        if (iso, admin_qid) not in wd_por_pais_qid and cap_lat is not None:
            wd_por_pais_qid[(iso, admin_qid)] = (admin_lbl, cap_lbl, cap_lat, cap_lng)

    paises_com_wikidata = set()
    for (pais_iso, admin_qid), (admin_lbl, cap_lbl, cap_lat, cap_lng) in wd_por_pais_qid.items():
        nm_admin_norm = normalizar_nome(admin_lbl)
        if not nm_admin_norm:
            continue

        # Ancora na cidade real mais próxima/homônima para não cair no centroide do deserto
        nome_final, lat_final, lng_final, gid_cidade, pop_final = ancorar_em_cidade_real(
            pais_iso, cap_lbl, cap_lat, cap_lng, cidades_por_pais
        )

        # Ignora se a capital regional for a própria capital nacional (ex: Bamako, Argel, Brazzaville)
        if pais_iso in pplc_por_pais:
            _, _, nat_lat, nat_lng = pplc_por_pais[pais_iso]
            if distancia_km(lat_final, lng_final, nat_lat, nat_lng) < 8.0:
                adm1_nome_com_capital.add((pais_iso, nm_admin_norm))
                paises_com_wikidata.add(pais_iso)
                continue

        if (pais_iso, nm_admin_norm) in adm1_nome_com_capital:
            continue
        if existe_capital_proxima(features, pais_iso, lat_final, lng_final, 1, 8.0):
            continue

        adm1_nome_com_capital.add((pais_iso, nm_admin_norm))
        paises_com_wikidata.add(pais_iso)
        if gid_cidade:
            vistas_gid.add(gid_cidade)

        features.append({
            "type": "Feature",
            "properties": {
                "id": gid_cidade or f"wd_{pais_iso}_{admin_qid}",
                "nome": nome_final,
                "pais": pais_iso,
                "nivel": 1,
                "tipo": "Capital de Estado / Província / Região de nível 1",
                "pop": pop_final,
            },
            "geometry": {"type": "Point", "coordinates": [lng_final, lat_final]},
        })

    # 3. Complemento GeoNames para Nível 1 (onde o Wikidata não cobriu) + Nível 2 e Nível 3 globais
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
            if (pais_iso, adm1) in adm1_com_capital or (nm_adm1_norm and (pais_iso, nm_adm1_norm) in adm1_nome_com_capital):
                continue
            if existe_capital_proxima(features, pais_iso, lat, lng, 1, 20.0):
                continue

            nivel, tipo = 1, "Capital de Estado / Província / Região de nível 1"
            chave_divisao = (1, pais_iso, adm1) if adm1 else (1, pais_iso, gid)
            if adm1:
                adm1_com_capital.add((pais_iso, adm1))
                if nm_adm1_norm:
                    adm1_nome_com_capital.add((pais_iso, nm_adm1_norm))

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

    print(f"Concluído: {len(features)} capitais sincronizadas salvas em {ARQUIVO_SAIDA}.")


if __name__ == "__main__":
    gerar_geojson()