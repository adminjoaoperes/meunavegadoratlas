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


def limpar_nome_admin(nome, nivel):
    nome = re.sub(r"\s+", " ", nome).strip()

    # Nível 1: preserva "Distrito Federal" / "Distrito Capital"
    if nivel == 1:
        nome = re.sub(
            r"^(Provincia|Província|Estado|Región|Region)\s+(de|del|do|da|of)\s+",
            "",
            nome,
            flags=re.IGNORECASE,
        )
        nome = re.sub(r"\s+(Province|State|Prefecture|Oblast)$", "", nome, flags=re.IGNORECASE)
        return nome.strip()

    # Níveis 2 e 3: remove prefixos/sufixos administrativos genéricos
    nome = re.sub(
        r"^(Departamento|Distrito|Partido|Municipio|Município|Província|Provincia|Región|Region|Governorate|Arrondissement)\s+(de|del|do|da|des|of)\s+",
        "",
        nome,
        flags=re.IGNORECASE,
    )
    if nivel >= 2:
        nome = re.sub(r"^District of\s+", "", nome, flags=re.IGNORECASE)

    nome = re.sub(
        r"\s+(Department|District|Subdistrict|Tehsil|Taluka|Regency|Governorate|Prefecture|Oblast|County|Municipality|Ilcesi|İlçesi|Bucagi|Bucağı)$",
        "",
        nome,
        flags=re.IGNORECASE,
    )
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

        contagem_admin = defaultdict(lambda: defaultdict(int))
        adm2_nomes_por_pais = defaultdict(list)
        for item in candidatos.values():
            contagem_admin[item["pais"]][item["fcode"]] += 1
            if item["fcode"] == "ADM2":
                adm2_nomes_por_pais[item["pais"]].append(item["nome_ascii"])

        ignorar_genericos = re.compile(
            r"^(CENTRO|URBANO|POTRERO|ASENT\.?|COLONIA|COMPANIA|COMPAÑIA|LINEA \d+|ESTANCIA|FINCA|BARRIO)\b",
            re.IGNORECASE,
        )

        # Regra padronizada global:
        # 1. ADM1 -> sempre Nível 1 (Estados, Províncias, Regiões).
        # 2. Se os ADM2 do país forem apenas "Divisions" estatísticas sem fronteira no mapa
        #    (ex: Paquistão, Índia, Bangladesh), pula ADM2 e promove os Distritos (ADM3) para Nível 2.
        # 3. Nos demais países, usa ADM2 como Nível 2 APENAS se houver subdivisões municipais abaixo dele
        #    (ADM3/ADM4) ou sedes regionais oficiais (PPLA2), mantendo França, Haiti, Chile, Argentina e Turquia
        #    no Nível 2 e bloqueando municípios no Brasil e Paraguai.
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

        for gid, item in candidatos.items():
            fcode = item["fcode"]
            pais_iso = item["pais"]
            c = contagem_admin[pais_iso]
            modo = estrutura_pais.get(pais_iso, "APENAS_ADM1")

            eh_territorio_especial = (c["PCLS"] + c["PCLD"] + c["TERR"]) > 0 and (c["PCLI"] + c["PCLIX"]) == 0

            if fcode == "PCLI" and not eh_territorio_especial:
                nivel = 0
            elif fcode in {"PCLIX", "PCLS", "PCLD", "TERR"} or (fcode == "PCLI" and eh_territorio_especial):
                nivel = 4
            elif fcode == "ADM1":
                nivel = 2 if (eh_territorio_especial and c["ADM2"] == 0) else 1
            elif fcode == "ADM2":
                if eh_territorio_especial or modo != "USA_ADM2":
                    continue
                nivel = 2
            elif fcode == "ADM3":
                if eh_territorio_especial:
                    continue
                if modo == "PULA_ADM2_USA_ADM3":
                    if item["pop"] > 0 and item["pop"] < 5000:
                        continue
                    nivel = 2
                elif (
                    modo == "USA_ADM2"
                    and c["ADM3"] <= 1500
                    and contagem_sedes[pais_iso]["PPLA3"] >= 10
                ):
                    # Subdivisão regional intermediária real de 3º nível (ex: Arrondissements da França)
                    # Ignora países onde ADM3 já são municípios em massa (ex: 8.131 municípios da Espanha)
                    nivel = 3
                else:
                    continue
            else:
                continue

            nome_final = melhor_pt[gid][1] if gid in melhor_pt else item["nome_ascii"]
            nome_final = limpar_nome_admin(nome_final, nivel)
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
