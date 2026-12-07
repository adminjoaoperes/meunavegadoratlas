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

    # Conta quantas sedes políticas existem em cada nível por país
    contagem_sedes = defaultdict(lambda: defaultdict(int))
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
                            int(colunas[14] or 0)
                        ))

    features = []
    vistas = set()

    for gid, nome, lat, lng, fcode, pais_iso, pop in candidatos:
        if gid in vistas:
            continue

        s = contagem_sedes[pais_iso]

        if fcode == "PPLC":
            nivel, tipo = 0, "Capital Nacional"
        elif fcode == "PPLA":
            nivel, tipo = 1, "Capital de Estado / Província / Região de nível 1"
        elif fcode == "PPLA2":
            # ADM2 só é uma divisão regional intermediária (e não o município final)
            # se houver um nível administrativo inferior com sedes próprias (PPLA3 >= 5)
            if s["PPLA3"] < 5:
                continue
            nivel, tipo = 2, "Capital Regional de nível 2"
        elif fcode == "PPLA3":
            # ADM3 só é uma divisão regional intermediária se houver sedes de nível 4 (PPLA4 >= 5)
            if s["PPLA4"] < 5:
                continue
            nivel, tipo = 3, "Capital Regional de nível 3"
        else:
            continue

        vistas.add(gid)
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

    ids_unicos = set()
    features_limpas = []
    for feat in features:
        gid = feat["properties"]["id"]
        if gid in ids_unicos:
            continue
        ids_unicos.add(gid)
        del feat["properties"]["pop"]
        features_limpas.append(feat)

    geojson = {"type": "FeatureCollection", "features": features_limpas}

    with open(ARQUIVO_SAIDA, "w", encoding="utf-8") as out:
        json.dump(geojson, out, ensure_ascii=False, separators=(",", ":"))

    print(f"Concluído: {len(features_limpas)} capitais verdadeiras salvas em {ARQUIVO_SAIDA}.")


if __name__ == "__main__":
    gerar_geojson()
