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
CODIGOS_ADMIN = {"ADM1", "ADM2", "ADM3", "ADM4"}

# Países onde o ADM2 é macro-divisão intermediária e os distritos reais estão no ADM3
# Apenas países onde o MapTiler desenha fronteiras reais no nível 3 e o ADM3 é distrito oficial (não companhia/vila rural)
PAISES_ADM3_DISTRITAL = {
    "PK", "BD", "NP", "TH", "VN", "PH", "UZ", "KG", "TJ", "TZ", "KE", "UG", "ET", "GH"
}
TERRITORIOS_ESPECIAIS_ISO = {"HK", "MO", "PR", "GU", "VI", "AS", "MP", "NC", "PF", "GL", "FO", "GI", "BM", "KY", "AW", "CW", "SX"}

def baixar_com_retry(url, destino, tentativas=3):
    for tentativa in range(1, tentativas + 1):
        try:
            print(f"Baixando {url} (tentativa {tentativa}/{tentativas})...")
            req = urllib.request.Request(
                url, headers={"User-Agent": "Mozilla/5.0 (AtlasMundialSeculoXXI/1.0)"}
            )
            with urllib.request.urlopen(req, timeout=300) as resp, open(destino, "wb") as out:
                while True:
                    bloco = resp.read(1024 * 1024)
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
    nome = re.sub(r"\s+", " ", nome).strip()
    nome = re.sub(r"^(Departamento|Distrito|Província|Provincia)\s+(de|del|do|da)\s+", "", nome, flags=re.IGNORECASE)
    nome = re.sub(r"\s+(District|Subdistrict|Tehsil|Taluka)$", "", nome, flags=re.IGNORECASE)
    # Transforma "Karachi Division" em "REGIÃO DE KARACHI" para não colidir com a cidade "Carachi"
    nome = re.sub(r"^(.+?)\s+Division$", r"REGIÃO DE \1", nome, flags=re.IGNORECASE)
    return nome.strip()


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
                        if feature_code == "ADM3" and pais_iso not in PAISES_ADM3_DISTRITAL:
                            continue
                        if feature_code == "ADM4" and pais_iso not in PAISES_COM_ADM4:
                            continue

                        gid = colunas[0]
                        nome_orig = colunas[1]
                        nome_ascii = colunas[2] or nome_orig
                        lat = round(float(colunas[4]), 3)
                        lng = round(float(colunas[5]), 3)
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

        os.remove(zip_countries_path)
        baixar_com_retry(URL_ALT_NAMES, zip_alt_path)

        print(f"2/3 Filtrando traduções em português para {len(candidatos)} divisões...")
        melhor_pt = {}
        with zipfile.ZipFile(zip_alt_path) as zf:
            with zf.open("alternateNamesV2.txt") as f:
                for linha_bytes in f:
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

        # Filtra nomes genéricos de localidades rurais que não correspondem a divisões políticas
        ignorar_genericos = re.compile(
            r"^(CENTRO|URBANO|POTRERO|ASENT\.?|COLONIA|COMPANIA|COMPAÑIA|LINEA \d+|ESTANCIA|FINCA|BARRIO)\b",
            re.IGNORECASE,
        )

        for gid, item in candidatos.items():
            fcode = item["fcode"]
            pais_iso = item["pais"]
            s = contagem_sedes[pais_iso]

            if fcode in {"PCLI", "PCLIX"} and pais_iso not in TERRITORIOS_ESPECIAIS_ISO:
                nivel = 0          # País soberano
            elif fcode in {"PCLS", "PCLD", "TERR"} or (fcode in {"PCLI", "PCLIX"} and pais_iso in TERRITORIOS_ESPECIAIS_ISO):
                nivel = 4          # Região Administrativa Especial / Território Autônomo (design próprio)
            elif fcode == "ADM1":
                # Subdivisões internas de microterritórios especiais (ex: distritos de Hong Kong/Macau) vão para nível 2
                nivel = 2 if pais_iso in TERRITORIOS_ESPECIAIS_ISO else 1
            elif fcode == "ADM2":
                if pais_iso in TERRITORIOS_ESPECIAIS_ISO:
                    continue
                if s["PPLA3"] < 5 and pais_iso not in PAISES_ADM3_DISTRITAL:
                    continue
                nivel = 2
            elif fcode == "ADM3":
                if pais_iso not in PAISES_ADM3_DISTRITAL or item["pop"] < 5000:
                    continue
                nivel = 3
            elif fcode == "ADM4":
                if pais_iso not in PAISES_COM_ADM4 or item["pop"] < 20000:
                    continue
                nivel = 5  # Subdivisão de nível 4 (Towns / Subdistritos)
                # Exige população mínima para evitar povoados/companhias rurais sem fronteira
                if item["pop"] < 5000:
                    continue
                nivel = 3
            else:
                continue

            nome_final = melhor_pt[gid][1] if gid in melhor_pt else item["nome_ascii"]
            nome_final = limpar_nome_admin(nome_final)
            if not nome_final or ignorar_genericos.match(nome_final):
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
