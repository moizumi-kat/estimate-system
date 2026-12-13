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
    """nets: [set((symnorm, term))] → {relay: {pole: {COM/NO/NC: (ext_frozenset, netids_frozenset)}}}。
    ext=同ネットの非自己メンバー、netids=その側のピンが属するネット番号集合(ブリッジが別ネットを繋ぐ判定用)。"""
    acc = collections.defaultdict(lambda: collections.defaultdict(lambda: collections.defaultdict(lambda: [set(), set()])))
    for i, ns in enumerate(nets):
        for (s, t) in ns:
            if not _RELAY.match(s):
                continue
            pf = _pole_of(t)
            if not pf:
                continue
            ext = set(o for (o, ot) in ns if o != s)
            if ext:
                acc[s][pf[0]][pf[1]][0] |= ext
                acc[s][pf[0]][pf[1]][1].add(i)
    rp = collections.defaultdict(lambda: collections.defaultdict(dict))
    for relay, pol in acc.items():
        for pole, sides in pol.items():
            for side, (ext, ids) in sides.items():
                rp[relay][pole][side] = (frozenset(ext), frozenset(ids))
    return rp


def _bridges_from_nets(nets):
    """nets → {relay: [(sideA_ext, sideB_ext), ...]}。接点ブリッジ=導通する2端子の外部ネット集合の対。
    C接点(COM+NO+NC)は (COM,NO) と (COM,NC) の2ブリッジへ分解。各ブリッジは必ず相異なる2ネットを繋ぐ。"""
    rp = _poles_from_nets(nets)
    out = collections.defaultdict(list)

    def add(relay, A, B):
        # A,B = (ext, netids)。ブリッジは必ず『相異なる2ネット』を繋ぐ(ネット番号集合が素=導通短絡/
        # 母線共有でない)。これにより同一母線rail(両側が同じネット)の過剰一致を防ぎつつ、同一機器が
        # 別ネットで両側に出る正当なブリッジ(例 30X接点がSPDXの別端子間を橋渡し)は拾える。
        ea, ia = A
        eb, ib = B
        if ea and eb and not (ia & ib):
            out[relay].append((ea, eb))
    for relay, pol in rp.items():
        for _pole, sides in pol.items():
            com = sides.get('COM')
            no = sides.get('NO')
            nc = sides.get('NC')
            if com and no:
                add(relay, com, no)
            if com and nc:
                add(relay, com, nc)
            if not com and no and nc:
                add(relay, no, nc)
    return out


def _match_bridges(tb, pb):
    """手本ブリッジ列を本番ブリッジ列へ1対1対応。各側が本番ブリッジの相異なる側の部分集合(側入替可)。
    本番の2側は接点の物理2端子＝別ネット＝『実際に橋渡ししている』。戻り: 対応した手本ブリッジのリスト。"""
    used = set()
    out = []
    for (a, b) in tb:
        for j, (pa, pbx) in enumerate(pb):
            if j in used:
                continue
            if (a <= pa and b <= pbx) or (a <= pbx and b <= pa):
                used.add(j)
                out.append((a, b))
                break
    return out


def rescue_pairs(prod_nets, truth_nets):
    """本番ネットと手本ネット(どちらも [set((symnorm, term))])から、機能等価が確認できた
    (リレーsymnorm, 相手symnorm) 対の集合を返す。採点側はこの対の netgap だけを機能hitに救済。
    接点ブリッジ照合(2側・相異なる本番側の部分集合・側入替可)＝本番が手本の指す2相手を実際に
    1接点で橋渡ししている時のみ対を確認＝過剰一致ゼロ。"""
    tb = _bridges_from_nets(truth_nets)
    pb = _bridges_from_nets(prod_nets)
    pairs = set()
    for relay in tb:
        for (a, b) in _match_bridges(tb[relay], pb.get(relay, [])):
            for o in (a | b):   # 手本が名指しした相手のみ(本番railの余剰は含めない)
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

