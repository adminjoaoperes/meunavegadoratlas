import io
import json
import re
import time
import urllib.parse
import urllib.request
import zipfile
from collections import defaultdict

URL_GEONAMES = "https://download.geonames.org/export/dump/allCountries.zip"
URL_COUNTRY_INFO = "https://download.geonames.org/export/dump/countryInfo.txt"
URL_WIKIDATA_SPARQL = "https://query.wikidata.org/sparql"
ARQUIVO_SAIDA = "rotulos_admin.geojson"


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


def baixar_nomes_paises_pt():
    """
    Obtém nomes oficiais em português dos países e territórios via Wikidata,
    com fallback para countryInfo.txt do GeoNames.
    """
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
            "User-Agent": "AtlasMundialSeculoXXI/2.0 (https://github.com/adminjoaoperes/meunavegadoratlas)",
            "Accept": "application/sparql-results+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            dados = json.loads(resp.read().decode("utf-8"))
        for b in dados.get("results", {}).get("bindings", []):
            iso = b.get("iso", {}).get("value", "").upper()
            lbl = b.get("countryLabel", {}).get("value", "")
            if iso and lbl and not lbl.startswith("Q") and iso not in nomes_pt:
                nomes_pt[iso] = lbl
    except Exception as e:
        print(f"Aviso nomes países Wikidata: {e}")
    return nomes_pt


def consultar_wikidata_rotulos_adm1(lista_isos):
    """
    Busca em lotes as divisões atuais de 1º nível (P150) no Wikidata para alinhar
    1-para-1 os rótulos regionais com as fronteiras do mapa e com capitais.geojson.
    """
    resultados = []
    lista_ordenada = sorted(set(lista_isos))
    tamanho_lote = 45

    for i in range(0, len(lista_ordenada), tamanho_lote):
        lote = lista_ordenada[i : i + tamanho_lote]
        valores_iso = " ".join(f'"{iso}"' for iso in lote)
        query = f"""
        SELECT DISTINCT ?iso ?admin ?adminLabel ?adminCoord ?capCoord WHERE {{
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
                coord_raw = b.get("adminCoord", {}).get("value", "") or b.get("capCoord", {}).get("value", "")

                m = re.match(r"Point\(([-\d.]+)\s+([-\d.]+)\)", coord_raw)
                if iso and admin_qid and admin_lbl and not admin_lbl.startswith("Q") and m:
                    lng = round(float(m.group(1)), 5)
                    lat = round(float(m.group(2)), 5)
                    resultados.append((iso, admin_qid, admin_lbl, lat, lng))
        except Exception as e:
            print(f"Aviso lote rótulos Wikidata {i}: {e}")
        time.sleep(0.5)

    return resultados


def gerar_geojson():
    nomes_paises_pt = baixar_nomes_paises_pt()

    print("Baixando base completa do GeoNames (allCountries)...")
    req = urllib.request.Request(
        URL_GEONAMES, headers={"User-Agent": "AtlasMundialSeculoXXI/2.0"}
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        dados_zip = resp.read()

    contagem_admin = defaultdict(lambda: defaultdict(int))
    contagem_sedes = defaultdict(lambda: defaultdict(int))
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

    # 2. Espinha Dorsal Wikidata para Rótulos de Nível 1 (sincronizado 1-para-1 com capitais.geojson)
    paises_soberanos = [
        iso for iso, c in contagem_admin.items()
        if (c["PCLI"] + c["PCLIX"]) > 0 and not (c["ADM2"] == 0 and pop_pais[iso] < 250000)
    ]
    wd_rotulos = consultar_wikidata_rotulos_adm1(paises_soberanos)
    wd_unicos = {}
    for iso, admin_qid, admin_lbl, lat, lng in wd_rotulos:
        if (iso, admin_qid) not in wd_unicos:
            wd_unicos[(iso, admin_qid)] = (admin_lbl, lat, lng)

    paises_cobertos_wd = set()
    for (pais_iso, admin_qid), (admin_lbl, lat, lng) in wd_unicos.items():
        # Limpa prefixos genéricos para exibição limpa no mapa (ex: "Região de Nara" -> "NARA")
        nome_limpo = re.sub(
            r"^(Região|Region|Région|Wilaya|Provincia|Província|Estado|Département|Department|Governorate|Gouvernorat)\s+(de|del|do|da|des|du|of|d')?\s*",
            "",
            admin_lbl,
            flags=re.IGNORECASE,
        ).strip() or admin_lbl

        nm_norm = normalizar_nome(nome_limpo)
        if not nm_norm or (pais_iso, nm_norm) in adm1_vistos_norm:
            continue

        adm1_vistos_norm.add((pais_iso, nm_norm))
        paises_cobertos_wd.add(pais_iso)
        features.append({
            "type": "Feature",
            "properties": {
                "id": f"wd_{pais_iso}_{admin_qid}",
                "nome": nome_limpo.upper(),
                "pais": pais_iso,
                "nivel": 1,
                "pop": 50000,
            },
            "geometry": {"type": "Point", "coordinates": [lng, lat]},
        })

    # 3. Complemento GeoNames para ADM1 (países sem Wikidata) + ADM2 e ADM3 globais
    for gid, nome, nome_ascii, lat, lng, fcode, pais_iso, adm1, adm2, adm3, pop in entidades_admin:
        if fcode in ("PCLI", "PCLIX", "PCLS", "PCLD", "TERR"):
            continue

        c = contagem_admin[pais_iso]
        modo = estrutura_pais.get(pais_iso, "APENAS_ADM1")
        eh_territorio_especial = (c["PCLS"] + c["PCLD"] + c["TERR"]) > 0 and (c["PCLI"] + c["PCLIX"]) == 0
        eh_micro_entidade = eh_territorio_especial or (c["ADM2"] == 0 and pop_pais[pais_iso] < 250000)

        if eh_micro_entidade:
            continue

        if fcode == "ADM1":
            if pais_iso in paises_cobertos_wd:
                continue
            nm_norm = normalizar_nome(nome_ascii or nome)
            if not nm_norm or (pais_iso, nm_norm) in adm1_vistos_norm:
                continue
            adm1_vistos_norm.add((pais_iso, nm_norm))
            nivel = 1

        elif fcode == "ADM2":
            if modo != "USA_ADM2":
                continue
            nivel = 2

        elif fcode == "ADM3":
            if modo == "PULA_ADM2_USA_ADM3":
                if pop > 0 and pop < 5000:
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
                "nome": nome.upper(),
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

    print(f"Concluído: {len(features)} rótulos sincronizados salvos em {ARQUIVO_SAIDA}.")


if __name__ == "__main__":
    gerar_geojson()