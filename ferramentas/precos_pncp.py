"""Robô dos PREÇOS GANHOS — roda no GitHub Actions (de graça), de hora em hora.

Baixa do PNCP (consulta pública, sem chave) as compras de GOIÁS de
dispensa e pregão, e guarda, de cada item que já tem vencedor: órgão,
CNPJ, cidade, data de publicação, data do resultado, descrição completa,
quantidade, valor estimado, valor homologado e a empresa que ganhou.

Ordem combinada com a dona (18/12/2026): começa 12 meses atrás e vem
para o mais recente, de 3 em 3 dias. Quando alcança ontem, passa a pegar
um dia por vez e a voltar nas compras dos últimos 60 dias que ainda não
tinham vencedor (o resultado costuma sair dias depois da publicação).

Saída: precos/indice.json + um arquivo por bloco de dias
(precos/AAAA-MM-DD.json). A tela "Preços ganhos" do sistema lê esses
arquivos e faz a busca no próprio navegador.

Só usa a biblioteca padrão do Python.
"""
import argparse, datetime as dt, json, os, sys, time, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor

UA = {"User-Agent": "Mozilla/5.0 (mizu-erp precos)", "Accept": "application/json"}
MODALIDADES = (8, 6, 7)          # dispensa, pregão eletrônico, pregão presencial
UF = "GO"
DIAS_POR_BLOCO = 3
DIAS_REVISITAR = 60              # volta pra pegar vencedor que saiu depois
MESES_GUARDAR = 13               # bloco mais velho que isso sai da base


class Falhou(Exception):
    """O PNCP não respondeu nem depois de insistir. Melhor parar e tentar
    na próxima rodada do que gravar um dia vazio que não estava vazio."""


def get(url):
    for k in range(7):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                b = r.read()
                return json.loads(b) if b else None
        except urllib.error.HTTPError as e:
            if e.code in (204, 404):
                return None
            time.sleep(5 + 5 * k if e.code == 429 else 3)
        except Exception:
            time.sleep(3 + 2 * k)
    raise Falhou(url)


def d2s(d): return d.strftime("%Y-%m-%d")
def s2d(s): return dt.date.fromisoformat(s)


def listar_compras(de, ate):
    compras = []
    for mod in MODALIDADES:
        pag = 1
        while True:
            r = get("https://pncp.gov.br/api/consulta/v1/contratacoes/publicacao"
                    f"?dataInicial={de:%Y%m%d}&dataFinal={ate:%Y%m%d}"
                    f"&codigoModalidadeContratacao={mod}&uf={UF}&pagina={pag}&tamanhoPagina=50")
            if not r or not r.get("data"):
                break
            compras += r["data"]
            if pag >= (r.get("totalPaginas") or 1):
                break
            pag += 1
    return compras


def itens_da_compra(c):
    cnpj = c["orgaoEntidade"]["cnpj"]; ano = c["anoCompra"]; seq = c["sequencialCompra"]
    base = f"https://pncp.gov.br/api/pncp/v1/orgaos/{cnpj}/compras/{ano}/{seq}"
    its = []
    try:
        for pag in range(1, 11):
            r = get(f"{base}/itens?pagina={pag}&tamanhoPagina=500")
            if not r:
                break
            its += r
            if len(r) < 500:
                break
    except Falhou:
        return [], 1          # conta como pendente: a revisita tenta de novo
    linhas, pend = [], 0
    for i in its:
        if not i.get("temResultado"):
            pend += 1
            continue
        try:
            rs = get(f"{base}/itens/{i['numeroItem']}/resultados") or []
        except Falhou:
            pend += 1
            continue
        for z in rs:
            if "cancel" in str(z.get("situacaoCompraItemResultadoNome") or "").lower():
                continue
            linhas.append([
                i.get("numeroItem"),
                (i.get("descricao") or "").strip(),
                z.get("quantidadeHomologada") or i.get("quantidade"),
                (i.get("unidadeMedida") or "").strip(),
                i.get("valorUnitarioEstimado"),
                z.get("valorUnitarioHomologado"),
                (z.get("dataResultado") or "")[:10],
                (z.get("nomeRazaoSocialFornecedor") or "").strip(),
                z.get("niFornecedor") or "",
                z.get("porteFornecedorNome") or "",
            ])
    return linhas, pend


def baixar_bloco(de, ate):
    compras = listar_compras(de, ate)
    with ThreadPoolExecutor(6) as ex:
        res = list(ex.map(itens_da_compra, compras))
    out = {"v": 1, "de": d2s(de), "ate": d2s(ate), "geradoEm": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "pendentes": 0, "compras": [], "itens": []}
    for c, (linhas, pend) in zip(compras, res):
        out["pendentes"] += pend
        if not linhas:
            continue
        ci = len(out["compras"])
        out["compras"].append([
            c["orgaoEntidade"]["cnpj"], (c["orgaoEntidade"].get("razaoSocial") or "").strip(),
            (c.get("unidadeOrgao") or {}).get("municipioNome") or "", (c.get("unidadeOrgao") or {}).get("ufSigla") or UF,
            c.get("modalidadeId"), str(c.get("numeroCompra") or ""), c["anoCompra"], c["sequencialCompra"],
            (c.get("dataPublicacaoPncp") or "")[:10],
        ])
        for l in linhas:
            out["itens"].append([ci] + l)
    return out, len(compras)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pasta", default="precos")
    ap.add_argument("--minutos", type=float, default=40)
    ap.add_argument("--inicio", default="")
    ap.add_argument("--hoje", default="")
    ap.add_argument("--max-blocos", type=int, default=0)
    a = ap.parse_args()
    os.makedirs(a.pasta, exist_ok=True)
    hoje = s2d(a.hoje) if a.hoje else (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=3)).date()
    ontem = hoje - dt.timedelta(days=1)
    caminho_ind = os.path.join(a.pasta, "indice.json")
    ind = json.load(open(caminho_ind, encoding="utf8")) if os.path.exists(caminho_ind) else {}
    ind.setdefault("versao", 1)
    ind.setdefault("uf", UF)
    ind.setdefault("inicio", a.inicio or d2s(hoje.replace(year=hoje.year - 1)))
    ind.setdefault("ate", "")
    ind.setdefault("arquivos", [])
    fim_tempo = time.time() + a.minutos * 60
    feitos = 0

    def gravar(bloco, n_compras, revisado):
        nome = bloco["de"] + ".json"
        with open(os.path.join(a.pasta, nome), "w", encoding="utf8") as f:
            json.dump(bloco, f, ensure_ascii=False, separators=(",", ":"))
        ind["arquivos"] = [x for x in ind["arquivos"] if x["nome"] != nome]
        ind["arquivos"].append({"nome": nome, "de": bloco["de"], "ate": bloco["ate"], "compras": n_compras,
                                "itens": len(bloco["itens"]), "pendentes": bloco["pendentes"], "revisado": revisado})
        ind["arquivos"].sort(key=lambda x: x["de"])
        ind["atualizadoEm"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with open(caminho_ind, "w", encoding="utf8") as f:
            json.dump(ind, f, ensure_ascii=False, indent=0)

    while time.time() < fim_tempo and (not a.max_blocos or feitos < a.max_blocos):
        prox = s2d(ind["ate"]) + dt.timedelta(days=1) if ind["ate"] else s2d(ind["inicio"])
        if prox <= ontem:
            fim = min(prox + dt.timedelta(days=DIAS_POR_BLOCO - 1), ontem)
            t = time.time()
            try:
                bloco, n = baixar_bloco(prox, fim)
            except Falhou as erro:
                print(f"PNCP nao respondeu ({erro}); paro aqui e tento na proxima rodada", flush=True)
                break
            gravar(bloco, n, d2s(hoje))
            ind["ate"] = d2s(fim)
            with open(caminho_ind, "w", encoding="utf8") as f:
                json.dump(ind, f, ensure_ascii=False, indent=0)
            print(f"bloco {d2s(prox)} a {d2s(fim)}: {n} compras, {len(bloco['itens'])} itens ganhos, "
                  f"{bloco['pendentes']} sem vencedor ainda ({time.time()-t:.0f}s)", flush=True)
            feitos += 1
            continue
        limite = d2s(hoje - dt.timedelta(days=DIAS_REVISITAR))
        cands = sorted([x for x in ind["arquivos"] if x["pendentes"] > 0 and x["ate"] >= limite
                        and x.get("revisado", "") < d2s(hoje)], key=lambda x: x.get("revisado", ""))
        if not cands:
            break
        x = cands[0]
        t = time.time()
        try:
            bloco, n = baixar_bloco(s2d(x["de"]), s2d(x["ate"]))
        except Falhou as erro:
            print(f"PNCP nao respondeu na revisita ({erro}); tento na proxima rodada", flush=True)
            break
        gravar(bloco, n, d2s(hoje))
        print(f"revisita {x['de']} a {x['ate']}: {len(bloco['itens'])} itens ganhos (antes {x['itens']}), "
              f"{bloco['pendentes']} ainda sem vencedor ({time.time()-t:.0f}s)", flush=True)
        feitos += 1

    # 12 meses + 1 de folga: bloco mais antigo que isso sai
    corte = d2s(hoje - dt.timedelta(days=31 * MESES_GUARDAR))
    for x in [x for x in ind["arquivos"] if x["ate"] < corte]:
        try: os.remove(os.path.join(a.pasta, x["nome"]))
        except FileNotFoundError: pass
    ind["arquivos"] = [x for x in ind["arquivos"] if x["ate"] >= corte]
    with open(caminho_ind, "w", encoding="utf8") as f:
        json.dump(ind, f, ensure_ascii=False, indent=0)
    print(f"base: {ind['inicio']} até {ind['ate'] or '(vazia)'}; {len(ind['arquivos'])} arquivos; "
          f"{sum(x['itens'] for x in ind['arquivos'])} itens ganhos")


if __name__ == "__main__":
    main()
