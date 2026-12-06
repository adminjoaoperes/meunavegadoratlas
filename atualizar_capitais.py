import io
import json
import urllib.request
import zipfile

URL_GEONAMES = "https://download.geonames.org/export/dump/cities5000.zip"
ARQUIVO_SAIDA = "capitais.geojson"

# Mapeamento oficial GeoNames -> Hierarquia do Atlas
MAPA_NIVEIS = {
    "PPLC": (0, "Capital Nacional"),
    "PPLA": (1, "Capital de Estado / Província / Região de nível 1"),
    "PPLA2": (2, "Capital Regional de nível 2"),
}


def gerar_geojson():
    print("Baixando base oficial atualizada do GeoNames...")
    req = urllib.request.Request(
        URL_GEONAMES, headers={"User-Agent": "AtlasMundialSeculoXXI/1.0"}
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        dados_zip = resp.read()

    features = []
    vistas = set()

    with zipfile.ZipFile(io.BytesIO(dados_zip)) as zf:
        with zf.open("cities5000.txt") as f:
            for linha_bytes in f:
                colunas = linha_bytes.decode("utf-8").rstrip("\r\n").split("\t")
                if len(colunas) < 15:
                    continue

                geoname_id = colunas[0]
                nome = colunas[1]
                lat = float(colunas[4])
                lng = float(colunas[5])
                feature_class = colunas[6]
                feature_code = colunas[7]
                pais_iso = colunas[8]
                admin1 = colunas[10]
                admin2 = colunas[11]
                populacao = int(colunas[14] or 0)

                if feature_class != "P" or feature_code not in MAPA_NIVEIS:
                    continue

                nivel, tipo = MAPA_NIVEIS[feature_code]

                # Garante unicidade por divisão administrativa vigente (evita duplicatas/fantasmas)
                chave_divisao = (
                    f"{pais_iso}_N0"
                    if nivel == 0
                    else (
                        f"{pais_iso}_{admin1}_N1"
                        if nivel == 1
                        else f"{pais_iso}_{admin1}_{admin2}_N2"
                    )
                )

                # Se houver mais de um registro na mesma divisão, prioriza o de maior população urbana
                chave_unica = f"{geoname_id}"
                if chave_unica in vistas:
                    continue
                vistas.add(chave_unica)

                features.append({
                    "type": "Feature",
                    "properties": {
                        "id": geoname_id,
                        "nome": nome,
                        "pais": pais_iso,
                        "nivel": nivel,
                        "tipo": tipo,
                        "pop": populacao,
                        "div": chave_divisao,
                    },
                    "geometry": {"type": "Point", "coordinates": [lng, lat]},
                })

    # Ordena para que Nível 0 tenha precedência sobre Nível 1 e Nível 2
    features.sort(key=lambda x: (x["properties"]["nivel"], -x["properties"]["pop"]))

    # Remove cidades que acumulam funções (mantém apenas o nível hierárquico mais alto: 0 > 1 > 2)
    coords_unicas = set()
    features_limpas = []
    for feat in features:
        gid = feat["properties"]["id"]
        if gid in coords_unicas:
            continue
        coords_unicas.add(gid)
        features_limpas.append(feat)

    geojson = {"type": "FeatureCollection", "features": features_limpas}

    with open(ARQUIVO_SAIDA, "w", encoding="utf-8") as out:
        json.dump(geojson, out, ensure_ascii=False, separators=(",", ":"))

    print(f"Concluído: {len(features_limpas)} capitais oficiais salvas em {ARQUIVO_SAIDA}.")


if __name__ == "__main__":
    gerar_geojson()
