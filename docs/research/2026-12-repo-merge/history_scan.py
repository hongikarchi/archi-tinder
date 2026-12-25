"""Scan every file version on a repo's main branch for secrets and personal data.

Prints kind, first commit, path and count only, never a value.
Usage: python -I history_scan.py <repo or bare clone>
"""
import re,subprocess,sys,collections
repo=sys.argv[1]
g=lambda *a,**k: subprocess.run(['git','-C',repo,*a],capture_output=True,**k).stdout
first={}
cur=None
for l in g('log','main','--reverse','--format=@%h','--raw','--no-abbrev','--no-renames').decode('utf8','replace').splitlines():
    if l.startswith('@'): cur=l[1:]
    elif l.startswith(':'):
        m,p=l.split('\t',1); b=m.split()[3]
        if set(b)!={'0'}: first.setdefault(b,(cur,p))
P={
'connection-string-with-password':r'(?:postgres(?:ql)?|mysql|redis|mongodb)(?:\+\w+)?://[^\s:/@<>{}$]+:([^\s@<>{}$]+)@',
'password-assignment':r'(?i)(?:password|passwd|pgpassword|secret|api_?key|access_key(?:_id)?|token)["\']?\s*[:=]\s*["\']([^"\'\s<>{}$]{8,})["\']',
'known-key-format':r'\b(?:sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|npg_[A-Za-z0-9]{8,}|napi_[a-z0-9]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{20,}|AIza[\w-]{35}|hf_[A-Za-z0-9]{30,}|eyJ[\w-]{15,}\.eyJ[\w-]{10,})',
'private-key-block':r'-----BEGIN [A-Z ]*PRIVATE KEY',
'neon-endpoint-id':r'\bep-[a-z]+-[a-z]+-[a-z0-9]{8}\b',
'email':r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b',
'phone-kr':r'(?<!\d)01[016789][- .]?\d{3,4}[- .]?\d{4}(?!\d)',
'phone-intl':r'(?<![\w.])\+\d{1,3}[ .()-]{1,2}\d[\d .()-]{6,14}\d',
'home-path-with-user':r'(?:/Users/|/home/|[Cc]:[\\/]+Users[\\/]+)([A-Za-z0-9._-]+)',
'r2-account-host':r'\b[0-9a-f]{32}\.r2\.cloudflarestorage\.com|pub-[0-9a-f]{32}\.r2\.dev',
}
P={k:re.compile(v) for k,v in P.items()}
dummy=re.compile(r'(?i)example|test|dummy|fake|placeholder|noreply|invalid|sentinel')
out=collections.defaultdict(lambda:[None,0,set(),0])
inp='\n'.join(first).encode()
data=g('cat-file','--batch',input=inp); i=0
while i<len(data):
    j=data.index(b'\n',i); h,t,n=data[i:j].split(); n=int(n); body=data[j+1:j+1+n].decode('utf8','replace'); i=j+2+n
    c,p=first[h.decode()]
    for k,r in P.items():
        for m in r.finditer(body):
            v=m.group(m.lastindex or 0); o=out[(k,p)]
            o[0]=o[0] or c; o[2].add(v); o[3]+=bool(dummy.search(m.group(0)))
live=set(g('ls-tree','-r','main','--name-only').decode().splitlines())
print('blobs',len(first))
agg=collections.defaultdict(list)
for (k,p),o in out.items(): agg[k].append((p,o))
for k,v in sorted(agg.items()):
    print(f'== {k}: {len(v)} paths')
    for p,o in sorted(v,key=lambda x:-len(x[1][2]))[:22]: print('  ',o[0],p,'distinct',len(o[2]),'dummy-like' if o[3] else '','' if p in live else 'HISTORY-ONLY')
