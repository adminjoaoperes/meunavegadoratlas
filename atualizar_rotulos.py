import json
import os
import re
import tempfile
import time
import urllib.request
import zipfile
from collections import defaultdict

URL_ALL_COUNTRIES = "https://download.geonames.org/export/dump/allCountries.zip"
URL_ALT_NAMES = "https://download.geonames.org/export/dump/alternateNamesV2.zip"
ARQUIVO_SAIDA = "rotulos_admin.geojson"

CODIGOS_PAIS = {"PCLI", "PCLD", "PCLIX", "PCLS", "TERR"}
CODIGOS_ADMIN = {"ADM1", "ADM2", "ADM3"}


def baixar_com_retry(url, destino, tentativas=3):
    for tentativa in range(1, tentativas + 1):
        try:
            print(f"Baixando {url} (tentativa {tentativa}/{tentativas})...")
            req = urllib.request.Request(
                url, headers={"User-Agent": "Mozilla/5.0 (AtlasMundialSeculoXXI/1.0)"}
            )
            with urllib.request.urlopen(req, timeout=300) as resp, open(destino, "wb") as out:
                while True:
                    bloco = resp.read(1024 * 1024)  # 1 MB por vez
                    if not bloco:
                        break
                    out.write(bloco)
            return
        except Exception as e:
            print(f"Aviso na tentativa {tentativa}: {e}")
            if tentativa == tentativas:
                raise
            time.sleep(5 * tentativa)


def limpar_nome_admin(nome):
    return re.sub(r"\s+", " ", nome).strip()


def gerar_rotulos_geojson():
    with tempfile.TemporaryDirectory() as tmpdir:
        zip_countries_path = os.path.join(tmpdir, "allCountries.zip")
        zip_alt_path = os.path.join(tmpdir, "alternateNamesV2.zip")

        baixar_com_retry(URL_ALL_COUNTRIES, zip_countries_path)

        print("1/3 Lendo divisões administrativas globais...")
        contagem_sedes = defaultdict(lambda: defaultdict(int))
        candidatos = {}

        with zipfile.ZipFile(zip_countries_path) as zf:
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

                    if feature_class == "A" and (feature_code in CODIGOS_PAIS or feature_code in CODIGOS_ADMIN):
                        gid = colunas[0]
                        nome_orig = colunas[1]
                        nome_ascii = colunas[2] or nome_orig
                        lat = round(float(colunas[4]), 5)
                        lng = round(float(colunas[5]), 5)
                        populacao = int(colunas[14] or 0)

                        candidatos[gid] = {
                            "id": gid,
                            "nome_ascii": nome_ascii,
                            "fcode": feature_code,
                            "pais": pais_iso,
                            "lat": lat,
                            "lng": lng,
                            "pop": populacao,
                        }

        # Remove o primeiro ZIP para liberar espaço em disco antes de baixar o segundo
        os.remove(zip_countries_path)

        baixar_com_retry(URL_ALT_NAMES, zip_alt_path)

        print(f"2/3 Filtrando traduções em português para {len(candidatos)} divisões...")
        melhor_pt = {}
        with zipfile.ZipFile(zip_alt_path) as zf:
            with zf.open("alternateNamesV2.txt") as f:
                for linha_bytes in f:
                    # Filtro ultra-rápido por bytes antes de decodificar a linha inteira
                    if b"\tpt\t" not in linha_bytes:
                        continue

                    colunas = linha_bytes.decode("utf-8").rstrip("\r\n").split("\t")
                    if len(colunas) < 4:
                        continue

                    gid = colunas[1]
                    if gid not in candidatos or colunas[2] != "pt":
                        continue

                    alt_name = colunas[3].strip()
                    if not alt_name:
                        continue

                    is_preferred = colunas[4] == "1" if len(colunas) > 4 else False
                    is_short = colunas[5] == "1" if len(colunas) > 5 else False
                    is_historic = colunas[7] == "1" if len(colunas) > 7 else False

                    if is_historic:
                        continue

                    score = (2 if is_short else 0) + (1 if is_preferred else 0)
                    if gid not in melhor_pt or score > melhor_pt[gid][0]:
                        melhor_pt[gid] = (score, alt_name)

        print("3/3 Gerando rotulos_admin.geojson...")
        features = []

        for gid, item in candidatos.items():
            fcode = item["fcode"]
            pais_iso = item["pais"]
            s = contagem_sedes[pais_iso]

            if fcode in CODIGOS_PAIS:
                nivel = 0
            elif fcode == "ADM1":
                nivel = 1
            elif fcode == "ADM2":
                if s["PPLA3"] < 5:
                    continue
                nivel = 2
            elif fcode == "ADM3":
                if s["PPLA4"] < 5:
                    continue
                nivel = 3
            else:
                continue

            nome_final = melhor_pt[gid][1] if gid in melhor_pt else item["nome_ascii"]
            nome_final = limpar_nome_admin(nome_final)
            if not nome_final:
                continue

            features.append({
                "type": "Feature",
                "properties": {
                    "id": gid,
                    "nome": nome_final,
                    "nivel": nivel,
                    "pais": pais_iso,
                    "pop": item["pop"],
                },
                "geometry": {"type": "Point", "coordinates": [item["lng"], item["lat"]]},
            })

        features.sort(key=lambda x: (x["properties"]["nivel"], -x["properties"]["pop"]))
        for feat in features:
            del feat["properties"]["pop"]

        geojson = {"type": "FeatureCollection", "features": features}
        with open(ARQUIVO_SAIDA, "w", encoding="utf-8") as out:
            json.dump(geojson, out, ensure_ascii=False, separators=(",", ":"))

        print(f"Concluído com sucesso: {len(features)} rótulos administrativos salvos em {ARQUIVO_SAIDA}.")


if __name__ == "__main__":
    gerar_rotulos_geojson()
