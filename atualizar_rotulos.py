import io
import json
import re
import urllib.request
import zipfile
from collections import defaultdict

URL_ALL_COUNTRIES = "https://download.geonames.org/export/dump/allCountries.zip"
URL_ALT_NAMES = "https://download.geonames.org/export/dump/alternateNamesV2.zip"
ARQUIVO_SAIDA = "rotulos_admin.geojson"

# Prefixos genéricos administrativos que podem ser limpos se desejado (opcional)
CODIGOS_PAIS = {"PCLI", "PCLD", "PCLIX", "PCLS", "TERR"}
CODIGOS_ADMIN = {"ADM1", "ADM2", "ADM3"}


def limpar_nome_admin(nome, nivel):
    # Evita rótulos vazios ou puramente numéricos
    nome = re.sub(r"\s+", " ", nome).strip()
    return nome


def gerar_rotulos_geojson():
    print("1/3 Baixando base completa do GeoNames (allCountries)...")
    req1 = urllib.request.Request(
        URL_ALL_COUNTRIES, headers={"User-Agent": "AtlasMundialSeculoXXI/1.0"}
    )
    with urllib.request.urlopen(req1, timeout=240) as resp:
        zip_countries = resp.read()

    contagem_sedes = defaultdict(lambda: defaultdict(int))
    candidatos = {}  # geoname_id -> dict

    with zipfile.ZipFile(io.BytesIO(zip_countries)) as zf:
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

                # Conta sedes políticas reais para validar níveis 2 e 3 (mesma lógica das capitais)
                if feature_class == "P" and feature_code in ("PPLC", "PPLA", "PPLA2", "PPLA3", "PPLA4"):
                    contagem_sedes[pais_iso][feature_code] += 1
                    continue

                # Coleta Países/Territórios (Nível 0) e Divisões Administrativas (Níveis 1, 2 e 3)
                if feature_class == "A" and (feature_code in CODIGOS_PAIS or feature_code in CODIGOS_ADMIN):
                    gid = colunas[0]
                    nome_orig = colunas[1]
                    nome_ascii = colunas[2] or nome_orig  # Já transliterado para o alfabeto latino!
                    lat = round(float(colunas[4]), 5)
                    lng = round(float(colunas[5]), 5)
                    populacao = int(colunas[14] or 0)

                    candidatos[gid] = {
                        "id": gid,
                        "nome_ascii": nome_ascii,
                        "nome_pt": None,
                        "fcode": feature_code,
                        "pais": pais_iso,
                        "lat": lat,
                        "lng": lng,
                        "pop": populacao,
                    }

    print(f"2/3 Baixando traduções em português (alternateNamesV2) para {len(candidatos)} divisões...")
    req2 = urllib.request.Request(
        URL_ALT_NAMES, headers={"User-Agent": "AtlasMundialSeculoXXI/1.0"}
    )
    with urllib.request.urlopen(req2, timeout=300) as resp:
        zip_alt = resp.read()

    # Lê traduções em português (isolanguage == 'pt') apenas para os IDs coletados
    melhor_pt = {}  # gid -> (prioridade, nome)
    with zipfile.ZipFile(io.BytesIO(zip_alt)) as zf:
        with zf.open("alternateNamesV2.txt") as f:
            for linha_bytes in f:
                colunas = linha_bytes.decode("utf-8").rstrip("\r\n").split("\t")
                if len(colunas) < 4:
                    continue

                gid = colunas[1]
                if gid not in candidatos:
                    continue

                lang = colunas[2]
                if lang != "pt":
                    continue

                alt_name = colunas[3].strip()
                if not alt_name:
                    continue

                is_preferred = colunas[4] == "1" if len(colunas) > 4 else False
                is_short = colunas[5] == "1" if len(colunas) > 5 else False
                is_historic = colunas[7] == "1" if len(colunas) > 7 else False

                if is_historic:
                    continue

                # Prioriza nome curto ou preferencial em português (ex: "França" em vez de "República Francesa")
                score = (2 if is_short else 0) + (1 if is_preferred else 0)
                if gid not in melhor_pt or score > melhor_pt[gid][0]:
                    melhor_pt[gid] = (score, alt_name)

    print("3/3 Filtrando hierarquia global e montando GeoJSON...")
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
                continue  # Ignora municípios brasileiros/mexicanos onde ADM2 é nível local
            nivel = 2
        elif fcode == "ADM3":
            if s["PPLA4"] < 5:
                continue  # Ignora comunas/municípios finais onde ADM3 não tem sub-regiões
            nivel = 3
        else:
            continue

        nome_final = melhor_pt[gid][1] if gid in melhor_pt else item["nome_ascii"]
        nome_final = limpar_nome_admin(nome_final, nivel)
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

    # Ordena por nível hierárquico e população para que o MapLibre priorize os rótulos principais
    features.sort(key=lambda x: (x["properties"]["nivel"], -x["properties"]["pop"]))
    for feat in features:
        del feat["properties"]["pop"]

    geojson = {"type": "FeatureCollection", "features": features}
    with open(ARQUIVO_SAIDA, "w", encoding="utf-8") as out:
        json.dump(geojson, out, ensure_ascii=False, separators=(",", ":"))

    print(f"Concluído: {len(features)} rótulos administrativos salvos em {ARQUIVO_SAIDA}.")


if __name__ == "__main__":
    gerar_rotulos_geojson()
