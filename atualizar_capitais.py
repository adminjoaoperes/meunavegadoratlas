import json
import os
import re
import unicodedata
from collections import defaultdict

ARQUIVO_CACHE_CASCATA = "_cascata_fronteiras.json"
ARQUIVO_SAIDA = "capitais.geojson"


def normalizar_nome(texto):
    if not texto:
        return ""
    texto = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    texto = re.sub(r"\s*\([^)]*\)", "", texto)
    return re.sub(r"[^a-z0-9]", "", texto.lower()).replace("k", "c").replace("y", "i")


def gerar_geojson():
    if not os.path.exists(ARQUIVO_CACHE_CASCATA):
        raise FileNotFoundError(
            f"Arquivo {ARQUIVO_CACHE_CASCATA} não encontrado. Execute atualizar_rotulos.py primeiro."
        )

    with open(ARQUIVO_CACHE_CASCATA, "r", encoding="utf-8") as f_cache:
        pacote = json.load(f_cache)

    paises_validos = set(pacote.get("paises_validos", []))
    capitais_wd_nacionais = pacote.get("capitais_nacionais_wd", [])
    sedes_nacionais_gn = pacote.get("capitais_nacionais_gn", [])
    capitais_regionais_cascata = pacote.get("capitais_regionais", [])

    features = []
    vistas_por_pais_e_nome = defaultdict(set)

    # 1. Capitais Nacionais (Nível 0 — Wikidata/Wikipédia PT + complemento GeoNames PPLC)
    wd_por_pais = defaultdict(list)
    for cap_w in capitais_wd_nacionais:
        wd_por_pais[cap_w["iso"]].append(cap_w)

    todos_paises = sorted(paises_validos | set(wd_por_pais.keys()) | {x["pais"] for x in sedes_nacionais_gn})
    for pais_iso in todos_paises:
        if wd_por_pais[pais_iso]:
            for idx_w, cap_w in enumerate(wd_por_pais[pais_iso]):
                nm = normalizar_nome(cap_w["nome"])
                if not nm or nm in vistas_por_pais_e_nome[pais_iso]:
                    continue
                vistas_por_pais_e_nome[pais_iso].add(nm)
                features.append({
                    "type": "Feature",
                    "properties": {
                        "id": f"wd_cap0_{pais_iso}_{idx_w}",
                        "nome": cap_w["nome"],
                        "pais": pais_iso,
                        "nivel": 0,
                        "capital": 1,
                    },
                    "geometry": {"type": "Point", "coordinates": [cap_w["lng"], cap_w["lat"]]},
                })
        else:
            for s_gn in sedes_nacionais_gn:
                if s_gn["pais"] != pais_iso:
                    continue
                nm = normalizar_nome(s_gn["nome"])
                if not nm or nm in vistas_por_pais_e_nome[pais_iso]:
                    continue
                vistas_por_pais_e_nome[pais_iso].add(nm)
                features.append({
                    "type": "Feature",
                    "properties": {
                        "id": s_gn["id"],
                        "nome": s_gn["nome"],
                        "pais": pais_iso,
                        "nivel": 0,
                        "capital": 1,
                    },
                    "geometry": {"type": "Point", "coordinates": [s_gn["lng"], s_gn["lat"]]},
                })

    # 2. Capitais Regionais (Níveis 1, 2 e 3) geradas pela cascata de fronteiras OpenMapTiles/OSM
    capitais_regionais_cascata.sort(key=lambda c: (c["nivel"], str(c["id"])))
    for cap in capitais_regionais_cascata:
        pais_iso = cap["pais"]
        nm = normalizar_nome(cap["nome"])
        if not nm or nm in vistas_por_pais_e_nome[pais_iso]:
            continue

        vistas_por_pais_e_nome[pais_iso].add(nm)
        features.append({
            "type": "Feature",
            "properties": {
                "id": cap["id"],
                "nome": cap["nome"],
                "pais": pais_iso,
                "nivel": cap["nivel"],
                "capital": cap["capital"],
            },
            "geometry": {"type": "Point", "coordinates": [cap["lng"], cap["lat"]]},
        })

    features.sort(key=lambda x: x["properties"]["nivel"])
    geojson = {"type": "FeatureCollection", "features": features}

    with open(ARQUIVO_SAIDA, "w", encoding="utf-8") as out:
        json.dump(geojson, out, ensure_ascii=False, separators=(",", ":"))

    if os.path.exists(ARQUIVO_CACHE_CASCATA):
        os.remove(ARQUIVO_CACHE_CASCATA)

    print(f"Concluído v12.0: {len(features)} capitais salvas em {ARQUIVO_SAIDA}.")


if __name__ == "__main__":
    gerar_geojson()