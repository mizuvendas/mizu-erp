"""Robô das MARCAS — Pesquisa de Preços do Compras.gov.br (só Goiás).

O PNCP não tem campo de marca; a Pesquisa de Preços do governo federal tem.
Ela só deixa consultar por "tipo de produto" (PDM do catálogo), então o robô
varre sozinho todos os tipos (~20 mil), um pedaço por rodada, e guarda os que
tiveram compra em Goiás nos últimos 12 meses. Depois de varrer tudo, começa
de novo (assim os tipos já achados são atualizados).

Saída, dentro de --pasta (ex.: dados/marcas):
  indice.json  {"v":1,"uf":"GO","atualizadoEm","varredura":{"proximo","total","ciclo"},
                "pdms":{"10383":["PAPEL HIGIÊNICO", 61], ...}}   (só os que têm dado)
  pdm/<codigo>.json  {"v":1,"pdm","nome","geradoEm",
                "itens":[[dataResultado, municipio, orgao, uasg, modalidade(5 pregão|6 dispensa),
                          idCompra, numeroItem, descricao, qtd, unidade, preco, marca,
                          cnpjFornecedor, nomeFornecedor, pncp("cnpj/ano/seq" ou "")]]}
  estado.json  lista de todos os PDMs (baixada de novo a cada 30 dias) + posição.

Só biblioteca padrão do Python.
"""
import argparse, datetime as dt, json, os, sys, time, urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor

BASE = 'https://dadosabertos.compras.gov.br'
UF = 'GO'
MODALIDADES = {5, 6}          # 5 = pregão, 6 = dispensa (7 inexigibilidade fica fora)


class Falhou(Exception):
    pass


def pegar(caminho, params, tentativas=5):
    url = BASE + caminho + '?' + urllib.parse.urlencode(params)
    espera = 3
    for n in range(tentativas):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'mizu-precos/1.0', 'Accept': 'application/json'})
            with urllib.request.urlopen(req, timeout=120) as r:
                if r.status == 204:
                    return None
                return json.loads(r.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            if e.code in (204, 404):
                return None
            if e.code == 400:
                return None
        except Exception:
            pass
        time.sleep(espera)
        espera = min(espera * 2, 60)
    raise Falhou(url)


def lista_pdms():
    todos, pagina = [], 1
    while True:
        j = pegar('/modulo-material/3_consultarPdmMaterial', {'pagina': pagina, 'tamanhoPagina': 500}, tentativas=7)
        if not j:
            break
        for p in j.get('resultado') or []:
            if p.get('codigoPdm') is not None:
                todos.append([int(p['codigoPdm']), (p.get('nomePdm') or '').strip()])
        if not j.get('paginasRestantes'):
            break
        pagina += 1
    todos.sort()
    return todos


def num(x):
    try:
        return round(float(x), 4)
    except Exception:
        return 0


def itens_do_pdm(cod, de, ate):
    linhas, pagina = [], 1
    while True:
        j = pegar('/modulo-pesquisa-preco/1_consultarMaterial', {
            'pagina': pagina, 'tamanhoPagina': 500, 'tipo': 'codigoPdm', 'codigo': cod,
            'estado': UF, 'dataCompraInicio': de, 'dataCompraFim': ate})
        if not j:
            break
        for r in j.get('resultado') or []:
            try:
                mod = int(r.get('modalidade') or 0)
            except Exception:
                mod = 0
            if mod not in MODALIDADES or num(r.get('precoUnitario')) <= 0:
                continue
            linhas.append([
                (r.get('dataResultado') or r.get('dataCompra') or '')[:10],
                (r.get('municipio') or '').strip(),
                (r.get('nomeOrgao') or '').strip(),
                (r.get('nomeUasg') or '').strip(),
                mod,
                str(r.get('idCompra') or ''),
                r.get('numeroItemCompra') or 0,
                ((r.get('descricaoItem') or r.get('descricaoDetalhadaItem') or '').strip())[:600],
                num(r.get('quantidade')),
                (r.get('siglaUnidadeFornecimento') or r.get('nomeUnidadeFornecimento') or '').strip(),
                num(r.get('precoUnitario')),
                (r.get('marca') or '').strip()[:80],
                ''.join(ch for ch in str(r.get('niFornecedor') or '') if ch.isdigit()),
                (r.get('nomeFornecedor') or '').strip(),
            ])
        if not j.get('paginasRestantes'):
            break
        pagina += 1
    linhas.sort(key=lambda x: x[0], reverse=True)
    return linhas


def compra_no_pncp(id_compra):
    """idCompra do Compras.gov.br -> "cnpj/ano/seq" do PNCP (para o link abrir;
    o link do próprio Compras.gov.br abre em branco)."""
    j = pegar('/modulo-contratacoes/1.1_consultarContratacoes_PNCP_14133_Id', {'tipo': 'idCompra', 'codigo': id_compra}, tentativas=3)
    for r in (j or {}).get('resultado') or []:
        if r.get('orgaoEntidadeCnpj') and r.get('anoCompraPncp') and r.get('sequencialCompraPncp'):
            return f"{r['orgaoEntidadeCnpj']}/{r['anoCompraPncp']}/{r['sequencialCompraPncp']}"
    return ''


def ler(caminho, padrao):
    try:
        with open(caminho, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return padrao


def gravar(caminho, obj):
    tmp = caminho + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, separators=(',', ':'))
    os.replace(tmp, caminho)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--pasta', required=True)
    ap.add_argument('--minutos', type=float, default=12)
    ap.add_argument('--hoje', default='')
    ap.add_argument('--max-pdms', type=int, default=0, help='para teste: no máximo N tipos nesta rodada')
    ap.add_argument('--so', default='', help='para teste: só estes códigos (vírgula)')
    a = ap.parse_args()

    hoje = dt.date.fromisoformat(a.hoje) if a.hoje else dt.date.today()
    de = (hoje - dt.timedelta(days=395)).isoformat()
    ate = hoje.isoformat()
    fim = time.time() + a.minutos * 60
    os.makedirs(os.path.join(a.pasta, 'pdm'), exist_ok=True)

    est = ler(os.path.join(a.pasta, 'estado.json'), {})
    ind = ler(os.path.join(a.pasta, 'indice.json'), {})
    pdms_ind = ind.get('pdms') or {}

    if not est.get('pdms') or (est.get('listaEm') or '') < (hoje - dt.timedelta(days=30)).isoformat():
        try:
            lista = lista_pdms()
            if len(lista) > 1000:
                est['pdms'] = lista
                est['listaEm'] = hoje.isoformat()
                print('lista de tipos:', len(lista))
        except Falhou as e:
            print('não consegui a lista de tipos:', e)
    lista = est.get('pdms') or []
    if not lista:
        print('sem lista de tipos; nada a fazer')
        return 0

    nomes = {c: n for c, n in lista}
    mapa = est.get('pncp') or {}          # idCompra -> "cnpj/ano/seq" ("" = não está no PNCP)

    def com_link(linhas):
        ids = [i for i in {l[5] for l in linhas} if i and i not in mapa]
        def um(i):
            try:
                return i, compra_no_pncp(i)
            except Falhou:
                return i, None
        for i, v in ex2.map(um, ids):
            if v is not None:
                mapa[i] = v
        for l in linhas:
            l.append(mapa.get(l[5], ''))
        return linhas
    if a.so:
        fila = [int(x) for x in a.so.split(',') if x.strip()]
        proximo = est.get('proximo', 0)
    else:
        proximo = int(est.get('proximo', 0)) % len(lista)
        fila = None

    feitos = falhas_seguidas = com_dado = 0
    LOTE = 8
    with ThreadPoolExecutor(4) as ex, ThreadPoolExecutor(4) as ex2:
        while time.time() < fim:
            if fila is not None:
                if not fila:
                    break
                lote, fila = fila[:LOTE], fila[LOTE:]
            else:
                lote = [lista[(proximo + k) % len(lista)][0] for k in range(LOTE)]
            res = list(ex.map(lambda c: _um(c, de, ate), lote))
            parou = False
            for cod, linhas in zip(lote, res):
                if linhas is None:            # falhou: fica para a próxima volta
                    falhas_seguidas += 1
                    if falhas_seguidas >= 24:
                        print('muitas falhas seguidas — parando esta rodada')
                        parou = True
                    continue
                falhas_seguidas = 0
                arq = os.path.join(a.pasta, 'pdm', f'{cod}.json')
                if linhas:
                    linhas = com_link(linhas)
                    gravar(arq, {'v': 1, 'pdm': cod, 'nome': nomes.get(cod, ''), 'geradoEm': ate, 'itens': linhas})
                    pdms_ind[str(cod)] = [nomes.get(cod, ''), len(linhas)]
                    com_dado += 1
                else:
                    if os.path.exists(arq):
                        os.remove(arq)
                    pdms_ind.pop(str(cod), None)
            feitos += len(lote)
            if fila is None:
                proximo += len(lote)
                if proximo >= len(lista):
                    proximo = 0
                    est['ciclo'] = int(est.get('ciclo', 0)) + 1
            if parou or (a.max_pdms and feitos >= a.max_pdms):
                break

    est['proximo'] = proximo
    est['pncp'] = mapa
    gravar(os.path.join(a.pasta, 'estado.json'), est)
    gravar(os.path.join(a.pasta, 'indice.json'), {
        'v': 1, 'uf': UF, 'atualizadoEm': dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'de': de, 'ate': ate,
        'varredura': {'proximo': proximo, 'total': len(lista), 'ciclo': int(est.get('ciclo', 0))},
        'pdms': pdms_ind})
    print(f'tipos consultados: {feitos}, com compra em GO: {com_dado}, posição {proximo}/{len(lista)}, '
          f'tipos com dado no total: {len(pdms_ind)}')
    return 0


def _um(cod, de, ate):
    try:
        return itens_do_pdm(cod, de, ate)
    except Falhou:
        return None


if __name__ == '__main__':
    sys.exit(main())
