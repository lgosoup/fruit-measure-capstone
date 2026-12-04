"""당도 4범위 나누기 + 조명 데모(다른 조명에서 기준판 색 보정). 사용: python -X utf8 model/범위_조명_분석.py <캡스톤 폴더>"""
import sys, os, numpy as np, pandas as pd, warnings; warnings.filterwarnings('ignore')
ROOT=sys.argv[1]; sys.path.insert(0, os.path.join(ROOT,'model')); import brix as B
from sklearn.ensemble import RandomForestRegressor, RandomForestClassifier
from sklearn.model_selection import GroupKFold
d=os.path.join(ROOT,'데이터셋')
df=B.load(d+'/측정.csv', d+'/당도.csv'); val=B.split_fruits(df)
VIS=[460,560,585,610,680]
def build(df, light_mult=None, bright=1.0):
    """light_mult: 가시광선 채널별 조명 배수(다른 조명 흉내). 귤과 기준판의 끈 값에 똑같이 곱한다(켠−끈은 그대로)."""
    df=df.copy()
    if light_mult is not None:
        for c in B.CHANNELS:
            k=light_mult.get(c,1.0)*bright
            net=df[f'on_{c}']-df[f'off_{c}']
            df[f'off_{c}']=(df[f'off_{c}']*k).round(2); df[f'on_{c}']=df[f'off_{c}']+net
    ind=df[(df.kind=='white')|(df.light=='실내등')]
    fr=B.reflectance(ind,B.CHANNELS); fr['id']=fr.fruit_id.astype(str)
    w=ind[ind.kind=='white'].groupby('session')[[f'off_{c}' for c in VIS]].mean()
    return fr,w
def feats(fr,w,corr_ref):
    dist=fr.distance_mm.to_numpy()
    def lr(a,b):
        v=np.log(np.clip(fr[f'r_{a}'],1e-3,None)/np.clip(fr[f'r_{b}'],1e-3,None)).to_numpy()
        for dd in [50,70,90]: m=dist==dd; v[m]-=corr_ref[(a,b,dd)]
        return v
    N=np.column_stack([lr(900,810),lr(940,810),lr(900,940),lr(730,810),lr(760,810)])
    raw=lambda a,b: np.log(np.clip(fr[f'off_{a}'],0.5,None)/np.clip(fr[f'off_{b}'],0.5,None)).to_numpy()
    ws=w.loc[fr.session.values]
    cal=lambda a,b: raw(a,b)-np.log(ws[f'off_{a}'].to_numpy()/ws[f'off_{b}'].to_numpy())   # 기준판으로 조명색 지우기
    pairs=[(680,610),(460,610),(560,610),(585,610)]
    Craw=np.column_stack([raw(a,b) for a,b in pairs]); Ccal=np.column_stack([cal(a,b) for a,b in pairs])
    dia=fr.diameter_mm.to_numpy(float)[:,None]
    return {'근적외선+지름':np.hstack([N,dia]),'근적외선+색(보정 전)+지름':np.hstack([N,Craw,dia]),'근적외선+색(기준판 보정)+지름':np.hstack([N,Ccal,dia])}
fr,w=build(df)
trm=~fr.id.isin(val).to_numpy(); y=fr.brix.to_numpy(float); ids=fr.id.to_numpy(); dist=fr.distance_mm.to_numpy()
corr_ref={}
for a,b in [(900,810),(940,810),(900,940),(730,810),(760,810)]:
    v=np.log(np.clip(fr[f'r_{a}'],1e-3,None)/np.clip(fr[f'r_{b}'],1e-3,None)).to_numpy()
    for dd in [50,70,90]: corr_ref[(a,b,dd)]=v[(dist==dd)&trm].mean()
F=feats(fr,w,corr_ref)
ytr=pd.Series(y[trm]).groupby(ids[trm]).first()
q=np.round(np.quantile(ytr,[.25,.5,.75]),1)
CANDS={'사분위(개수 같게) '+str(list(q)):list(q),'11/12/13':[11,12,13],'11.5/12.5/13.5':[11.5,12.5,13.5],'11/12.5/14':[11,12.5,14],'11.5/12.5/14':[11.5,12.5,14]}
def binit(v,cuts): return np.digitize(v,cuts)
def score(pred_bin,true_bin):
    ex=(pred_bin==true_bin).mean(); near=(np.abs(pred_bin-true_bin)<=1).mean()
    rec=[(pred_bin[true_bin==k]==k).mean() for k in range(4) if (true_bin==k).any()]
    return ex,near,np.mean(rec)
def cv_pred(X,seed=0):
    Xt,yt,gt=X[trm],y[trm],ids[trm]; p=np.empty(len(yt))
    for a,b in GroupKFold(5).split(Xt,yt,gt):
        p[b]=RandomForestRegressor(400,min_samples_leaf=5,max_features=0.5,random_state=seed,n_jobs=-1).fit(Xt[a],yt[a]).predict(Xt[b])
    return p
print('학습 귤 당도 사분위:',q)
print('\n[학습 안 교차검증] 4범위: 정확히 맞힘 / 한 칸 안 / 범위별 고르게 (찍기 = 가장 많은 범위)')
P={k:cv_pred(X) for k,X in F.items()}
for cn,cuts in CANDS.items():
    tb=binit(y[trm],cuts); cnt=np.bincount(binit(ytr.values,cuts),minlength=4)
    # 예측값 분포가 좁으니(평균으로 쏠림) 예측값의 학습 내 분위로 경계 맞추기도 비교
    print(f' 경계 {cn}  범위별 귤 수 {list(cnt)}  찍기 {np.bincount(tb).max()/len(tb):.0%}')
    for k,p in P.items():
        ex,near,bal=score(binit(p,cuts),tb)
        pc=np.quantile(p,np.cumsum(cnt)[:-1]/cnt.sum())  # 예측값을 같은 비율로 나눔(쏠림 보정)
        ex2,near2,bal2=score(binit(p,pc),tb)
        print(f'    {k:24s} 그대로: {ex:.0%}/{near:.0%}/{bal:.0%}   비율맞춤: {ex2:.0%}/{near2:.0%}/{bal2:.0%}')

def cum_prob(X,cuts,seed=0,Xte=None,trmask=None):
    """누적 분류: P(당도≥경계)를 경계마다 따로 학습 → 범위 확률"""
    def fitpred(Xa,ya,Xb):
        ps=[RandomForestClassifier(400,min_samples_leaf=5,max_features=0.5,random_state=seed,n_jobs=-1).fit(Xa,ya>=c).predict_proba(Xb)[:,1] for c in cuts]
        ps=np.maximum.accumulate(np.column_stack(ps)[:,::-1],axis=1)[:,::-1]  # 단조
        pr=np.column_stack([1-ps[:,0]]+[ps[:,i]-ps[:,i+1] for i in range(len(cuts)-1)]+[ps[:,-1]])
        return pr
    if Xte is not None: return fitpred(X[trm],y[trm],Xte)
    Xt,yt,gt=X[trm],y[trm],ids[trm]; pr=np.empty((len(yt),len(cuts)+1))
    for a,b in GroupKFold(5).split(Xt,yt,gt): pr[b]=fitpred(Xt[a],yt[a],Xt[b])
    return pr
print('\n[누적 분류 + 확실할 때만 판정] 학습 안 교차검증, 근적외선+색(기준판 보정)+지름')
X=F['근적외선+색(기준판 보정)+지름']
for cn,cuts in CANDS.items():
    tb=binit(y[trm],cuts); pr=cum_prob(X,cuts); pb=pr.argmax(1)
    ex,near,bal=score(pb,tb); far=(np.abs(pb-tb)>=2).mean()
    # 무작위 기준(범위 비율대로 찍기)의 2칸 이상 틀림
    pri=np.bincount(tb,minlength=4)/len(tb); farr=sum(pri[i]*pri[j] for i in range(4) for j in range(4) if abs(i-j)>=2)
    top=pr.max(1); keep=top>=np.quantile(top,0.5)
    exk=(pb[keep]==tb[keep]).mean(); fark=(np.abs(pb[keep]-tb[keep])>=2).mean()
    print(f' {cn:34s} 정확 {ex:.0%} 고르게 {bal:.0%} 2칸이상 틀림 {far:.0%}(무작위 {farr:.0%}) | 확실한 절반만: 정확 {exk:.0%}, 2칸이상 {fark:.0%}')
    if cn.startswith('사분위') or cn=='11/12.5/14':
        print('   혼동표(행=실제, 열=판정)\n', pd.crosstab(tb,pb).to_string().replace('\n','\n   '))

print('\n=== 조명 데모: 원래 실내등으로 학습 → 다른 조명에서 검증 60개 (기준판도 그 조명에서 다시 찍었다고 가정)')
def planck(lam_nm,T):
    l=lam_nm*1e-9; h=6.626e-34;c=3e8;k=1.381e-23
    return 1/(l**5*(np.exp(h*c/(l*k*T))-1))
def mult(Tnew,Told=4000):
    r={c:planck(c,Tnew)/planck(c,Told) for c in B.CHANNELS}; s=r[610]; return {c:v/s for c,v in r.items()}
LIGHTS={'원래 실내등':(None,1.0),'전구색 2700K':(mult(2700),1.0),'주광색 6500K':(mult(6500),1.0),
        '어두움 ×0.4':({},0.4),'밝음 ×2.5':({},2.5),'전구색+어두움':(mult(2700),0.4)}
print('  조명 배수(610=1):', {k:{c:round(v[c],2) for c in [460,560,585,680]} for k,(v,_) in LIGHTS.items() if v})
cuts=list(q)
models={}
for k in F:
    models[k]=(RandomForestRegressor(400,min_samples_leaf=5,max_features=0.5,random_state=0,n_jobs=-1).fit(F[k][trm],y[trm]),
               cum_prob(F[k],cuts,Xte=F[k][:1]) is not None)
te=~trm; tb=binit(y[te],cuts)
print(f'  {"조명":14s} ' + ' | '.join(f'{k} (RMSE / 4범위 정확)' for k in F))
for ln,(lm,br) in LIGHTS.items():
    f2,w2=build(df,lm if lm is not None else None,br) if lm is not None else (fr,w)
    F2=feats(f2,w2,corr_ref); outs=[]
    for k in F:
        p=models[k][0].predict(F2[k][te]); rm=np.sqrt(np.mean((p-y[te])**2))
        pr=cum_prob(F[k],cuts,Xte=F2[k][te]); ex=(pr.argmax(1)==tb).mean()
        outs.append(f'{rm:.2f} / {ex:.0%}')
    print(f'  {ln:14s} ' + ' | '.join(f'{o:>30s}' for o in outs))
print(f'  (찍기: RMSE {np.sqrt(np.mean((y[te]-y[trm].mean())**2)):.2f}, 4범위 {np.bincount(tb).max()/len(tb):.0%})')

print('\n=== 검증 60개 혼동표 (기준판 보정, 사분위 경계, 한 번 측정)')
pr=cum_prob(F['근적외선+색(기준판 보정)+지름'],cuts,Xte=F['근적외선+색(기준판 보정)+지름'][te]); pb=pr.argmax(1)
print(pd.crosstab(pd.Series(tb,name='실제'),pd.Series(pb,name='판정')))
print('맨 아래 범위를 맨 아래·아래 둘로 판정', f"{(pb[tb==0]<=1).mean():.0%}", '맨 위를 위 둘로', f"{(pb[tb==3]>=2).mean():.0%}",
      '아래 절반/위 절반 맞힘', f"{((pb>=2)==(tb>=2)).mean():.0%}")
