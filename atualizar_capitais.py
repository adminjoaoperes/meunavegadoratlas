import io
import json
import urllib.request
import zipfile

URL_GEONAMES = "https://download.geonames.org/export/dump/allCountries.zip"
ARQUIVO_SAIDA = "capitais.geojson"

# Mapeamento oficial GeoNames -> Hierarquia completa do Atlas (sem filtro de população)
MAPA_NIVEIS = {
    "PPLC": (0, "Capital Nacional"),
    "PPLA": (1, "Capital de Estado / Província / Região de nível 1"),
    "PPLA2": (2, "Capital Regional de nível 2"),
    "PPLA3": (3, "Capital Regional de nível 3"),
}


def gerar_geojson():
    print("Baixando base completa do GeoNames (allCountries)...")
    req = urllib.request.Request(
        URL_GEONAMES, headers={"User-Agent": "AtlasMundialSeculoXXI/1.0"}
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        dados_zip = resp.read()

    features = []
    vistas = set()

    with zipfile.ZipFile(io.BytesIO(dados_zip)) as zf:
        with zf.open("allCountries.txt") as f:
            for linha_bytes in f:
                colunas = linha_bytes.decode("utf-8").rstrip("\r\n").split("\t")
                if len(colunas) < 15:
                    continue

                feature_class = colunas[6]
                feature_code = colunas[7]

                # Filtra exclusivamente sedes administrativas oficiais (Níveis 0, 1, 2 e 3)
                if feature_class != "P" or feature_code not in MAPA_NIVEIS:
                    continue

                geoname_id = colunas[0]
                if geoname_id in vistas:
                    continue
                vistas.add(geoname_id)

                nome = colunas[1]
                lat = round(float(colunas[4]), 5)
                lng = round(float(colunas[5]), 5)
                pais_iso = colunas[8]
                populacao = int(colunas[14] or 0)
                nivel, tipo = MAPA_NIVEIS[feature_code]

                features.append({
                    "type": "Feature",
                    "properties": {
                        "id": geoname_id,
                        "nome": nome,
                        "pais": pais_iso,
                        "nivel": nivel,
                        "tipo": tipo,
                        "pop": populacao,
                    },
                    "geometry": {"type": "Point", "coordinates": [lng, lat]},
                })

    # Ordena para que o nível hierárquico mais alto (0 > 1 > 2 > 3) tenha precedência
    features.sort(key=lambda x: (x["properties"]["nivel"], -x["properties"]["pop"]))

    # Remove duplicatas caso uma mesma cidade acumule funções em múltiplos níveis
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

    print(f"Concluído: {len(features_limpas)} capitais oficiais (níveis 0 a 3) salvas em {ARQUIVO_SAIDA}.")


if __name__ == "__main__":
    gerar_geojson()
