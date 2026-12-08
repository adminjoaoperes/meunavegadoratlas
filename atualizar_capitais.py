import io
import json
import urllib.request
import zipfile
from collections import defaultdict

URL_GEONAMES = "https://download.geonames.org/export/dump/allCountries.zip"
ARQUIVO_SAIDA = "capitais.geojson"


def gerar_geojson():
    print("Baixando base completa do GeoNames (allCountries)...")
    req = urllib.request.Request(
        URL_GEONAMES, headers={"User-Agent": "AtlasMundialSeculoXXI/1.0"}
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        dados_zip = resp.read()

    contagem_sedes = defaultdict(lambda: defaultdict(int))
    contagem_admin = defaultdict(lambda: defaultdict(int))
    adm2_nomes_por_pais = defaultdict(list)
    candidatos = []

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

                if feature_class == "A" and feature_code in ("ADM1", "ADM2", "ADM3", "ADM4"):
                    contagem_admin[pais_iso][feature_code] += 1
                    if feature_code == "ADM2":
                        adm2_nomes_por_pais[pais_iso].append(colunas[2] or colunas[1])
                    continue

                if feature_class == "P" and feature_code in ("PPLC", "PPLA", "PPLA2", "PPLA3", "PPLA4"):
                    contagem_sedes[pais_iso][feature_code] += 1
                    if feature_code in ("PPLC", "PPLA", "PPLA2", "PPLA3"):
                        candidatos.append((
                            colunas[0],
                            colunas[1],
                            round(float(colunas[4]), 5),
                            round(float(colunas[5]), 5),
                            feature_code,
                            pais_iso,
                            colunas[10],  # admin1_code
                            colunas[11],  # admin2_code
                            colunas[12],  # admin3_code
                            int(colunas[14] or 0),
                        ))

    # Sincroniza a estrutura política exatamente com atualizar_rotulos.py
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
            (2 <= n2 <= 1200 and (n3 >= 30 or n4 >= 30))
            or (2 <= n2 <= 1200 and n3 < 20 and s["PPLA2"] >= 5)
        ):
            estrutura_pais[pais_iso] = "USA_ADM2"
        else:
            estrutura_pais[pais_iso] = "APENAS_ADM1"

    # Ordena antes para que, se houver duas sedes na mesma divisão, vença a de maior população
    candidatos.sort(key=lambda x: -x[9])

    features = []
    vistas_gid = set()
    vistas_divisao = set()

    for gid, nome, lat, lng, fcode, pais_iso, adm1, adm2, adm3, pop in candidatos:
        if gid in vistas_gid:
            continue

        modo = estrutura_pais.get(pais_iso, "APENAS_ADM1")

        if fcode == "PPLC":
            nivel, tipo = 0, "Capital Nacional"
            chave_divisao = (0, pais_iso)
        elif fcode == "PPLA":
            nivel, tipo = 1, "Capital de Estado / Província / Região de nível 1"
            chave_divisao = (1, pais_iso, adm1) if adm1 else (1, pais_iso, gid)
        elif fcode == "PPLA2":
            if modo != "USA_ADM2":
                continue
            # Evita pontos "fantasmas" em sedes rurais/administrativas sem cidade correspondente (ex: Oxfordshire)
            if pop < 5000:
                continue
            nivel, tipo = 2, "Capital Regional de nível 2"
            chave_divisao = (2, pais_iso, adm1, adm2) if adm2 else (2, pais_iso, gid)
        elif fcode == "PPLA3":
            if modo != "PULA_ADM2_USA_ADM3":
                continue
            if pop < 5000:
                continue
            nivel, tipo = 2, "Capital Regional de nível 2"
            chave_divisao = (2, pais_iso, adm1, adm2, adm3) if adm3 else (2, pais_iso, gid)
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

    print(f"Concluído: {len(features)} capitais verdadeiras salvas em {ARQUIVO_SAIDA}.")


if __name__ == "__main__":
    gerar_geojson()