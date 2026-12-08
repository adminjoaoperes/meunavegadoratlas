import io
import json
import math
import re
import urllib.parse
import urllib.request
import zipfile
from collections import defaultdict

URL_GEONAMES = "https://download.geonames.org/export/dump/allCountries.zip"
URL_WIKIDATA_SPARQL = "https://query.wikidata.org/sparql"
ARQUIVO_SAIDA = "capitais.geojson"


def normalizar_nome(texto):
    texto = re.sub(
        r"^(Wilaya|Provincia|Província|Estado|Región|Region|Prefecture|Oblast|Distrito|Département|Department)\s+(de|del|do|da|of|d')?\s*",
        "",
        texto,
        flags=re.IGNORECASE,
    )
    texto = re.sub(
        r"\s+(Province|Província|Provincia|State|Estado|Region|Região|Región|Prefecture|Oblast|District|Distrito|Department)$",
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


def existe_capital_proxima(features, pais_iso, lat, lng, nivel, raio_km=45.0):
    for f in features:
        if f["properties"]["pais"] == pais_iso and f["properties"]["nivel"] == nivel:
            flon, flat = f["geometry"]["coordinates"]
            if distancia_km(lat, lng, flat, flon) < raio_km:
                return True
    return False


def consultar_wikidata_capitais_adm1(isos_faltantes):
    """
    Consulta rápida e direcionada ao Wikidata apenas para os países com ADM1 sem capital no GeoNames.
    """
    if not isos_faltantes:
        return []

    valores_iso = " ".join(f'"{iso}"' for iso in sorted(isos_faltantes))
    query = f"""
    SELECT DISTINCT ?iso ?adminLabel ?capLabel ?coord WHERE {{
      VALUES ?iso {{ {valores_iso} }}
      ?country wdt:P297 ?iso .
      {{ ?country wdt:P150 ?admin . }} UNION {{ ?admin wdt:P131 ?country . }}
      FILTER NOT EXISTS {{ ?admin wdt:P576 ?dissolved . }}
      ?admin wdt:P36 ?cap .
      ?cap wdt:P625 ?coord .
      SERVICE wikibase:label {{ bd:serviceParam wikibase:language "pt,en,fr,es". }}
    }}
    """
    url = URL_WIKIDATA_SPARQL + "?format=json&query=" + urllib.parse.quote(query)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "AtlasMundialSeculoXXI/1.0 (https://github.com/adminjoaoperes/meunavegadoratlas)",
            "Accept": "application/sparql-results+json",
        },
    )
    resultados = []
    try:
        print(f"Consultando Wikidata SPARQL para {len(isos_faltantes)} países com lacunas...")
        with urllib.request.urlopen(req, timeout=90) as resp:
            dados = json.loads(resp.read().decode("utf-8"))
        for b in dados.get("results", {}).get("bindings", []):
            iso = b.get("iso", {}).get("value", "").upper()
            admin_lbl = b.get("adminLabel", {}).get("value", "")
            cap_lbl = b.get("capLabel", {}).get("value", "")
            coord_raw = b.get("coord", {}).get("value", "")
            m = re.match(r"Point\(([-\d.]+)\s+([-\d.]+)\)", coord_raw)
            if iso and admin_lbl and cap_lbl and m and not cap_lbl.startswith("Q"):
                lng = round(float(m.group(1)), 5)
                lat = round(float(m.group(2)), 5)
                resultados.append((iso, admin_lbl, cap_lbl, lat, lng))
        print(f"Wikidata retornou {len(resultados)} pares divisão/capital.")
    except Exception as e:
        print(f"Aviso: falha ao consultar Wikidata ({e}). Seguindo apenas com GeoNames.")
    return resultados


def gerar_geojson():
    print("Baixando base completa do GeoNames (allCountries)...")
    req = urllib.request.Request(
        URL_GEONAMES, headers={"User-Agent": "AtlasMundialSeculoXXI/1.0"}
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

    # Mapeia províncias que possuem pelo menos uma PPLA com nome diferente da própria província
    adm1_tem_ppla_distinta = set()
    for item in cidades_brutas:
        if item[5] == "PPLA" and item[7]:
            pais_iso, adm1 = item[6], item[7]
            nome_adm1_orig, nome_adm1_ascii = nomes_adm1_por_chave.get((pais_iso, adm1), ("", ""))
            if normalizar_nome(item[2] or item[1]) != normalizar_nome(nome_adm1_ascii or nome_adm1_orig):
                adm1_tem_ppla_distinta.add((pais_iso, adm1))

    cidades = []
    for item in cidades_brutas:
        fcode, pais_iso, pop = item[5], item[6], item[10]
        nm_norm = normalizar_nome(item[2] or item[1])
        if (
            fcode in ("PPLC", "PPLA", "PPLA2", "PPLA3")
            or pop >= 3000
            or (pais_iso, nm_norm) in nomes_adm1_normalizados
        ):
            cidades.append(item)

    estrutura_pais = {}
    for pais_iso, c in contagem_admin.items():
        s = contagem_sedes[pais_iso]
        n2, n3, n4 = c["ADM2"], c["ADM3"], c["ADM4"]

        nomes_adm2 = adm2_nomes_por_pais[pais_iso]
        qtd_division = sum(1 for nm in nomes_adm2 if nm.lower().endswith(" division"))
        eh_pais_de_divisions = len(nomes_adm2) > 0 and (qtd_division / len(nomes_adm2)) >= 0.4

        if eh_pais_de_divisions and n3 >= 10:
            estrutura_pais[pais_iso] = "PULA_ADM2_USA_ADM3"
        elif (
            (2 <= n2 <= 4000 and (n3 >= 30 or n4 >= 30))
            or (2 <= n2 <= 1200 and n3 < 20 and s["PPLA2"] >= 5)
        ):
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

    pplc_por_pais = {}
    for item in cidades:
        if item[5] == "PPLC" and item[6] not in pplc_por_pais:
            pplc_por_pais[item[6]] = item

    # 1ª Passada: Capitais Nacionais, de Nível 1, de Nível 2 e de Nível 3
    for gid, nome, nome_ascii, lat, lng, fcode, pais_iso, adm1, adm2, adm3, pop in cidades:
        if gid in vistas_gid:
            continue

        c = contagem_admin[pais_iso]
        modo = estrutura_pais.get(pais_iso, "APENAS_ADM1")
        eh_territorio_especial = (c["PCLS"] + c["PCLD"] + c["TERR"]) > 0 and (c["PCLI"] + c["PCLIX"]) == 0
        eh_micro_entidade = eh_territorio_especial or (c["ADM2"] == 0 and pop_pais[pais_iso] < 250000)

        if fcode == "PPLC":
            nivel = 4 if eh_territorio_especial else 0
            tipo = "Capital de Território / Região Especial" if eh_territorio_especial else "Capital Nacional"
            chave_divisao = (0, pais_iso)
            if adm1:
                adm1_com_capital.add((pais_iso, adm1))
                n_orig, n_asc = nomes_adm1_por_chave.get((pais_iso, adm1), ("", ""))
                adm1_nome_com_capital.add((pais_iso, normalizar_nome(n_asc or n_orig)))

        elif fcode == "PPLA":
            if eh_micro_entidade:
                if (0, pais_iso) in vistas_divisao:
                    continue
                nivel = 4 if eh_territorio_especial else 0
                tipo = "Capital de Território / Região Especial" if eh_territorio_especial else "Capital Nacional"
                chave_divisao = (0, pais_iso)
            else:
                if pais_iso in pplc_por_pais and pplc_por_pais[pais_iso][7] == adm1:
                    continue

                nome_adm1_orig, nome_adm1_ascii = nomes_adm1_por_chave.get((pais_iso, adm1), ("", ""))
                nm_cid_norm = normalizar_nome(nome_ascii or nome)
                nm_adm1_norm = normalizar_nome(nome_adm1_ascii or nome_adm1_orig)

                if nm_cid_norm == nm_adm1_norm and (pais_iso, adm1) in adm1_tem_ppla_distinta:
                    continue
                if nm_cid_norm == nm_adm1_norm and pop < 50000 and pais_iso in pplc_por_pais:
                    continue
                if nm_adm1_norm and (pais_iso, nm_adm1_norm) in adm1_nome_com_capital:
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
            elif modo == "USA_ADM2" and (c["ADM4"] >= 50 or contagem_sedes[pais_iso]["PPLA4"] >= 5):
                nivel, tipo = 3, "Capital Regional de nível 3"
            else:
                continue
            chave_divisao = (nivel, pais_iso, adm1, adm2, adm3) if adm3 else (nivel, pais_iso, gid)

        else:
            continue

        if chave_divisao in vistas_divisao:
            continue
        if nivel == 1 and existe_capital_proxima(features, pais_iso, lat, lng, 1, 45.0):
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

    # 2ª Passada (Fallback GeoNames): ADM1 que ficou sem PPLA
    cidades_por_pop = sorted(cidades, key=lambda x: -x[10])

    # 2A (Prioritário): Busca cidade homônima dentro do mesmo admin1_code (ex: Bordj Badji Mokhtar)
    cidades_por_nome_e_adm1 = {}
    for item in cidades_por_pop:
        chave_nm = (item[6], item[7], normalizar_nome(item[2] or item[1]))
        if chave_nm[1] and chave_nm[2] and chave_nm not in cidades_por_nome_e_adm1:
            cidades_por_nome_e_adm1[chave_nm] = item

    for (pais_iso, adm1), (nome_adm1_orig, nome_adm1_ascii) in nomes_adm1_por_chave.items():
        nm_adm1_norm = normalizar_nome(nome_adm1_ascii or nome_adm1_orig)
        if (pais_iso, adm1) in adm1_com_capital or (1, pais_iso, adm1) in vistas_divisao:
            continue
        if nm_adm1_norm and (pais_iso, nm_adm1_norm) in adm1_nome_com_capital:
            continue
        c = contagem_admin[pais_iso]
        if c["ADM2"] == 0 and pop_pais[pais_iso] < 250000:
            continue

        chave_nm = (pais_iso, adm1, nm_adm1_norm)
        if chave_nm in cidades_por_nome_e_adm1:
            gid, nome, _, lat, lng, _, _, _, _, _, pop = cidades_por_nome_e_adm1[chave_nm]
            if gid not in vistas_gid and not existe_capital_proxima(features, pais_iso, lat, lng, 1, 45.0):
                adm1_com_capital.add((pais_iso, adm1))
                if nm_adm1_norm:
                    adm1_nome_com_capital.add((pais_iso, nm_adm1_norm))
                vistas_divisao.add((1, pais_iso, adm1))
                vistas_gid.add(gid)
                features.append({
                    "type": "Feature",
                    "properties": {
                        "id": gid,
                        "nome": nome,
                        "pais": pais_iso,
                        "nivel": 1,
                        "tipo": "Capital de Estado / Província / Região de nível 1",
                        "pop": pop,
                    },
                    "geometry": {"type": "Point", "coordinates": [lng, lat]},
                })

    # 2C (Blindado para ADM1 órfão de PPLA, ex: Kouilou -> Loango):
    # Roda ANTES do 2B (maior cidade) para priorizar sedes administrativas oficiais (PPLA2/PPLA3)
    # vinculadas ao admin1_code que ainda não tem nenhuma capital de Nível 1.
    sedes_sub_por_adm1 = defaultdict(list)
    for item in cidades_por_pop:
        if item[5] in ("PPLA2", "PPLA3") and item[7]:
            sedes_sub_por_adm1[(item[6], item[7])].append(item)

    for (pais_iso, adm1), (nome_adm1_orig, nome_adm1_ascii) in nomes_adm1_por_chave.items():
        nm_adm1_norm = normalizar_nome(nome_adm1_ascii or nome_adm1_orig)
        if (pais_iso, adm1) in adm1_com_capital or (1, pais_iso, adm1) in vistas_divisao:
            continue
        if nm_adm1_norm and (pais_iso, nm_adm1_norm) in adm1_nome_com_capital:
            continue

        c = contagem_admin[pais_iso]
        if c["ADM2"] == 0 and pop_pais[pais_iso] < 250000:
            continue

        candidatas = sedes_sub_por_adm1.get((pais_iso, adm1), [])
        if not candidatas:
            continue

        # Prioriza PPLA2 sobre PPLA3
        candidatas.sort(key=lambda x: (0 if x[5] == "PPLA2" else 1, -x[10]))
        gid, nome, _, lat, lng, _, _, _, _, _, pop = candidatas[0]
        if gid in vistas_gid:
            continue

        adm1_com_capital.add((pais_iso, adm1))
        if nm_adm1_norm:
            adm1_nome_com_capital.add((pais_iso, nm_adm1_norm))
        vistas_divisao.add((1, pais_iso, adm1))
        vistas_gid.add(gid)
        features.append({
            "type": "Feature",
            "properties": {
                "id": gid,
                "nome": nome,
                "pais": pais_iso,
                "nivel": 1,
                "tipo": "Capital de Estado / Província / Região de nível 1",
                "pop": pop,
            },
            "geometry": {"type": "Point", "coordinates": [lng, lat]},
        })
        
    # 2B (Secundário): Se não houver cidade homônima, pega a maior cidade pelo admin1_code (pop >= 5000)
    for gid, nome, nome_ascii, lat, lng, fcode, pais_iso, adm1, adm2, adm3, pop in cidades_por_pop:
        if not adm1 or gid in vistas_gid or pop < 5000:
            continue
        if (pais_iso, adm1) not in nomes_adm1_por_chave:
            continue
        nome_adm1_orig, nome_adm1_ascii = nomes_adm1_por_chave[(pais_iso, adm1)]
        nm_adm1_norm = normalizar_nome(nome_adm1_ascii or nome_adm1_orig)
        if (pais_iso, adm1) in adm1_com_capital or (1, pais_iso, adm1) in vistas_divisao:
            continue
        if nm_adm1_norm and (pais_iso, nm_adm1_norm) in adm1_nome_com_capital:
            continue

        c = contagem_admin[pais_iso]
        eh_micro_entidade = (c["ADM2"] == 0 and pop_pais[pais_iso] < 250000)
        if eh_micro_entidade:
            continue
        if existe_capital_proxima(features, pais_iso, lat, lng, 1, 45.0):
            continue

        adm1_com_capital.add((pais_iso, adm1))
        if nm_adm1_norm:
            adm1_nome_com_capital.add((pais_iso, nm_adm1_norm))
        vistas_divisao.add((1, pais_iso, adm1))
        vistas_gid.add(gid)
        features.append({
            "type": "Feature",
            "properties": {
                "id": gid,
                "nome": nome,
                "pais": pais_iso,
                "nivel": 1,
                "tipo": "Capital de Estado / Província / Região de nível 1",
                "pop": pop,
            },
            "geometry": {"type": "Point", "coordinates": [lng, lat]},
        })
        
    # 3ª Passada (Fonte Complementar Web - Wikidata): preenche ADM1 recentes que ficaram sem capital
    faltantes_adm1 = {}
    isos_faltantes = set()
    for (pais_iso, adm1), (nome_adm1_orig, nome_adm1_ascii) in nomes_adm1_por_chave.items():
        nm_adm1_norm = normalizar_nome(nome_adm1_ascii or nome_adm1_orig)
        if (pais_iso, adm1) in adm1_com_capital or (1, pais_iso, adm1) in vistas_divisao:
            continue
        if nm_adm1_norm and (pais_iso, nm_adm1_norm) in adm1_nome_com_capital:
            continue
        c = contagem_admin[pais_iso]
        if c["ADM2"] == 0 and pop_pais[pais_iso] < 250000:
            continue
        if nm_adm1_norm:
            faltantes_adm1[(pais_iso, nm_adm1_norm)] = (pais_iso, adm1)
            isos_faltantes.add(pais_iso)

    if faltantes_adm1:
        wikidata_rows = consultar_wikidata_capitais_adm1(isos_faltantes)
        for iso, admin_lbl, cap_lbl, lat, lng in wikidata_rows:
            chave_norm = (iso, normalizar_nome(admin_lbl))
            if chave_norm not in faltantes_adm1:
                continue

            pais_iso, adm1 = faltantes_adm1[chave_norm]
            if (pais_iso, adm1) in adm1_com_capital or chave_norm in adm1_nome_com_capital:
                continue

            # Só bloqueia se for praticamente a mesma coordenada (< 5 km), pois faltantes_adm1
            # já garante que este ADM1 ainda não possui nenhuma capital atribuída.
            if existe_capital_proxima(features, pais_iso, lat, lng, 1, 5.0):
                continue

            adm1_com_capital.add((pais_iso, adm1))
            adm1_nome_com_capital.add(chave_norm)
            vistas_divisao.add((1, pais_iso, adm1))
            features.append({
                "type": "Feature",
                "properties": {
                    "id": f"wd_{pais_iso}_{adm1}",
                    "nome": cap_lbl,
                    "pais": pais_iso,
                    "nivel": 1,
                    "tipo": "Capital de Estado / Província / Região de nível 1",
                    "pop": 10000,
                },
                "geometry": {"type": "Point", "coordinates": [lng, lat]},
            })

    features.sort(key=lambda x: (x["properties"]["nivel"], -x["properties"]["pop"]))
    for feat in features:
        del feat["properties"]["pop"]

    geojson = {"type": "FeatureCollection", "features": features}

    with open(ARQUIVO_SAIDA, "w", encoding="utf-8") as out:
        json.dump(geojson, out, ensure_ascii=False, separators=(",", ":"))

    print(f"Concluído: {len(features)} capitais verdadeiras salvas em {ARQUIVO_SAIDA}.")


if __name__ == "__main__":
    gerar_geojson()
