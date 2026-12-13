# -*- coding: utf-8 -*-
"""機能等価ブリッジ救済(制御リレー接点の極番号非依存照合)。

制御リレー(RU4S/RU2S/MY 等の多極)の接点は、どの極(pole)を使うか・COM/NO/NC のどちら側を
どちらへ繋ぐかが製造・設計で任意化される(CLAUDE.md「別NO接点=OK/接点両側=OK」)。トレーサは
機器を正しく同一ネットへ繋いでいるのに、極番号の割付が手本と違うだけで netgap になる
(LEARNING_NOTES 0bc-147 で裏取り)。

ここでは「リレーの極(=COM/NO/NC の外部ネット集合の三つ組)」を手本と本番で突き合わせ、
**手本の各側が本番のある極の対応する側の部分集合**(側ラベルの入替は許す)のときだけ対応とみなす。
部分集合を要求するため、本番が手本の指す相手を実際に橋渡ししている時のみ一致＝**過剰一致ゼロ
(◎誤答ゼロ)**。対応した極が触る(リレー,相手)対だけを rescue_pairs として返し、採点側はこの対に
限って netgap を機能hitへ救済する(追加のみ＝recall単調非減少＝回帰ゼロ)。

既定OFF(fromto_score._FUNC_BRIDGE)。本モジュールは読取専用で副作用なし。
"""
import re
import os
import glob
import collections

# 多極制御リレー(極番号任意化の対象)。主開閉器(52/88等の"機器名"そのもの)や計器は含めない。
_RELAY = re.compile(r'^(30[A-Z]+|SPDX|BZX|CX|DTX|27[A-Z]?|43[A-Z]|2BZ|AX|AXR)\d')


def _norm(s):
    return str(s).upper().replace('-', '').replace(' ', '')


def _pole_of(pin):
    """RU/MY系ソケットのピン→(極番号, 側)。COM9-12/NO5-8/NC1-4。それ以外は None(=対象外)。"""
    m = re.sub(r'\D', '', str(pin))
    if not m:
        return None
    p = int(m)
    if 1 <= p <= 4:
        return (p, 'NC')
    if 5 <= p <= 8:
        return (p - 4, 'NO')
    if 9 <= p <= 12:
        return (p - 8, 'COM')
    return None


def _poles_from_nets(nets):
    """nets: [set((symnorm, term))] → {relay: {pole: {COM/NO/NC: set(ext)}}}。ext=同ネットの非自己メンバー。"""
    rp = collections.defaultdict(lambda: collections.defaultdict(lambda: collections.defaultdict(set)))
    for ns in nets:
        for (s, t) in ns:
            if not _RELAY.match(s):
                continue
            pf = _pole_of(t)
            if not pf:
                continue
            ext = set(o for (o, ot) in ns if o != s)
            if ext:
                rp[s][pf[0]][pf[1]] |= ext
    return rp


def _match_poles(tpoles, ppoles):
    """手本の各極を本番の極へ『各非空側が本番の相異なる側の部分集合』で1対1対応(側ラベル入替可)。
    戻り: 対応した (手本極, 本番極) のリスト。厳格部分集合＝過剰一致なし。"""
    used = set()
    out = []
    for tp, tsides in tpoles.items():
        tv = [frozenset(tsides.get(k, set())) for k in ('COM', 'NO', 'NC')]
        tv = [x for x in tv if x]
        if not tv:
            continue
        for pp, psides in ppoles.items():
            if pp in used:
                continue
            pv = [frozenset(psides.get(k, set())) for k in ('COM', 'NO', 'NC')]
            pv = [x for x in pv if x]
            rem = list(pv)
            ok = True
            for ts in tv:
                hit = next((i for i, ps in enumerate(rem) if ts <= ps), None)
                if hit is None:
                    ok = False
                    break
                rem.pop(hit)
            if ok:
                used.add(pp)
                out.append((tp, pp))
                break
    return out


def rescue_pairs(prod_nets, truth_nets):
    """本番ネットと手本ネット(どちらも [set((symnorm, term))])から、機能等価が確認できた
    (リレーsymnorm, 相手symnorm) 対の集合を返す。採点側はこの対の netgap だけを機能hitに救済。"""
    tp = _poles_from_nets(truth_nets)
    pp = _poles_from_nets(prod_nets)
    pairs = set()
    for relay in tp:
        for (tpole, _ppole) in _match_poles(tp[relay], pp.get(relay, {})):
            for _side, ext in tp[relay][tpole].items():
                for o in ext:
                    pairs.add((relay, o))
    return pairs


def _msym(m):
    dev = (m.get('device') or '').strip()
    no = (m.get('no') or '').strip()
    return '%s-%s' % (dev, no) if no else dev


def _prod_nets_raw(seiban_dir):
    """本番の生ネット(端子は未フォールド) [set((symnorm, rawterm))]。完成化(coil補完)込みでトレース。"""
    from . import harness_sheet as HS
    from . import fromto_score as S
    from . import complete_terminals as CT
    import shutil
    seq = S._seq_paths(seiban_dir)
    skel = S._skel_paths(seiban_dir)
    cseq, t1 = CT.complete_for_trace(seq)
    cskel, t2 = CT.complete_for_trace(skel)
    try:
        sheet = HS.build_sheet(cseq, skel_paths=cskel,
                               seiban=os.path.basename(seiban_dir.rstrip('/')).split('_')[0])
    finally:
        for t in (t1, t2):
            if t:
                shutil.rmtree(t, ignore_errors=True)
    return [set((_norm(_msym(m)), str(m.get('terminal') or '')) for m in r.get('members', []))
            for r in (sheet or [])]


def _truth_nets_raw(seiban_dir):
    """手本の生ネット(ロケーター解決のみ・端子は未フォールド) [set((symnorm, rawterm))]。"""
    from . import fromto_score as S
    from . import fromto_truth as ft
    base_letter, base_circs = S._letter_bases(seiban_dir)
    edges = []
    for f in sorted(glob.glob(os.path.join(seiban_dir, 'FromToデータ_*.txt'))):
        try:
            wires = ft.parse(f)
        except Exception:
            continue
        votes = collections.Counter()
        for w in wires:
            for e in w['ends']:
                c = S._circ3(ft.endpoint_sym(e))
                for b in base_circs:
                    if c and c in base_circs[b]:
                        votes[b] += 1
        fbase = votes.most_common(1)[0][0] if votes else None

        def res(e, comp):
            s = ft.endpoint_sym(e).upper()
            if re.fullmatch(r'[A-Z]', s):
                cc = S._circ3(ft.endpoint_sym(comp))
                cand = [bb for bb in base_circs if cc and cc in base_circs[bb]]
                bb = cand[0] if len(cand) == 1 else fbase
                if bb and (bb, s) in base_letter:
                    return base_letter[(bb, s)]
            return ft.endpoint_sym(e)
        for w in wires:
            a, b = w['ends']
            edges.append(((_norm(res(a, b)), str(S._nterm(a['term']))),
                          (_norm(res(b, a)), str(S._nterm(b['term'])))))
    par = {}

    def find(x):
        par.setdefault(x, x)
        while par[x] != x:
            par[x] = par[par[x]]
            x = par[x]
        return x
    for u, v in edges:
        par.setdefault(u, u)
        par.setdefault(v, v)
        par[find(u)] = find(v)
    groups = collections.defaultdict(set)
    for n in par:
        groups[find(n)].add(n)
    return list(groups.values())


_CACHE = {}


def rescue_for(seiban_dir):
    """製番ディレクトリ→機能等価が確認できた(リレーsymnorm, 相手symnorm)対の集合(両向き)。
    過剰一致ゼロ(厳格部分集合)・読取専用。採点の netgap 救済にのみ使う。"""
    key = os.path.abspath(seiban_dir.rstrip('/'))
    if key in _CACHE:
        return _CACHE[key]
    try:
        pairs = rescue_pairs(_prod_nets_raw(seiban_dir), _truth_nets_raw(seiban_dir))
    except Exception:
        pairs = set()
    both = set(pairs) | set((b, a) for (a, b) in pairs)
    _CACHE[key] = both
    return both

