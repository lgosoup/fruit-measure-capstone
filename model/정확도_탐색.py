"""3범위 정확도 높이기 탐색(입력·모델·정답·반복 평균 비교). 사용: python -X utf8 model/정확도_탐색.py <캡스톤 폴더>"""
import sys, os, numpy as np, pandas as pd, warnings; warnings.filterwarnings('ignore')
ROOT=sys.argv[1]; sys.path.insert(0, os.path.join(ROOT,'model')); import brix as B
from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor, HistGradientBoostingClassifier, ExtraTreesClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.model_selection import GroupKFold
from sklearn.metrics import log_loss
d=os.path.join(ROOT,'데이터셋')
df=B.load(d+'/측정.csv', d+'/당도.csv'); val=B.split_fruits(df)
det=pd.read_csv(d+'/당도_상세.csv',encoding='utf-8-sig'); det['id']=det.과일번호.astype(str)
ind=df[(df.kind=='white')|(df.light=='실내등')]
fr=B.reflectance(ind,B.CHANNELS); fr['id']=fr.fruit_id.astype(str)
VIS=[410,435,460,510,535,560,585,610,645,680,705]
w=ind[ind.kind=='white'].groupby('session')[[f'off_{c}' for c in B.CHANNELS]].mean()
trm=~fr.id.isin(val).to_numpy(); ids=fr.id.to_numpy()
y=fr.brix.to_numpy(float)
y_avg=fr.id.map(det.set_index('id')[['당도_디지털','당도_아날로그']].mean(1)).to_numpy(float)
ld=np.log(fr.distance_mm.to_numpy(float))
def dcorr(v):  # 거리 곡선(log 거리 2차식)을 학습 귤로 맞춰 뺌 — 연속 거리에도 쓸 수 있게
    c=np.polyfit(ld[trm],v[trm],2); return v-np.polyval(c,ld)
lr=lambda a,b: dcorr(np.log(np.clip(fr[f'r_{a}'],1e-3,None)/np.clip(fr[f'r_{b}'],1e-3,None)).to_numpy())
ws=w.loc[fr.session.values]
cref=lambda c: np.log(np.clip(fr[f'off_{c}'],0.5,None).to_numpy()/ws[f'off_{c}'].to_numpy())  # 기준판 보정한 실내등 반사
col=lambda a,b: cref(a)-cref(b)
N5=np.column_stack([lr(900,810),lr(940,810),lr(900,940),lr(730,810),lr(760,810)])
C4=np.column_stack([col(680,610),col(460,610),col(560,610),col(585,610)])
Call=np.column_stack([col(c,610) for c in VIS if c!=610])
bright=dcorr(cref(610))[:,None]               # 껍질 밝기(기준판 대비)
Nabs=np.column_stack([dcorr(-np.log(np.clip(fr[f'r_{c}'],1e-3,None)).to_numpy()) for c in B.NIR])  # 거리 보정 흡광도
dia=fr.diameter_mm.to_numpy(float)[:,None]
cuts=[11.6,13.3]
SETS={'기본(근적외선5+색4+지름)':np.hstack([N5,C4,dia]),
      '+가시광선 전체 색':np.hstack([N5,Call,dia]),
      '+껍질 밝기':np.hstack([N5,C4,bright,dia]),
      '+근적외선 흡광도':np.hstack([N5,Nabs,C4,dia]),
      '860 뺌':np.hstack([np.delete(N5,[],1),C4,dia]),
      '전부':np.hstack([N5,Nabs,Call,bright,dia])}
def cum(mk,Xa,ya,Xb):
    ps=np.column_stack([mk().fit(Xa,ya>=c).predict_proba(Xb)[:,1] for c in cuts])
    ps[:,1]=np.minimum(ps[:,1],ps[:,0])
    return np.column_stack([1-ps[:,0],ps[:,0]-ps[:,1],ps[:,1]])
def direct(mk,Xa,ya,Xb):
    lab=np.digitize(ya,cuts); m=mk().fit(Xa,lab); return m.predict_proba(Xb)
def reg(mk,Xa,ya,Xb):
    r=RandomForestRegressor(400,min_samples_leaf=5,max_features=0.5,random_state=0,n_jobs=-1).fit(Xa,ya); p=r.predict(Xb)
    res=ya-r.oob_prediction_ if hasattr(r,'oob_prediction_') else None
    s=0.95  # 잔차 표준편차(대략)로 범위 확률
    from scipy.stats import norm
    a=norm.cdf((cuts[0]-p)/s); b=norm.cdf((cuts[1]-p)/s); return np.column_stack([a,b-a,1-b])
RF=lambda:RandomForestClassifier(400,min_samples_leaf=5,max_features=0.5,random_state=0,n_jobs=-1)
RFb=lambda:RandomForestClassifier(400,min_samples_leaf=5,max_features=0.5,class_weight='balanced',random_state=0,n_jobs=-1)
ET=lambda:ExtraTreesClassifier(600,min_samples_leaf=5,max_features=0.5,random_state=0,n_jobs=-1)
GB=lambda:HistGradientBoostingClassifier(max_depth=3,learning_rate=0.05,max_iter=200,random_state=0)
LG=lambda:make_pipeline(StandardScaler(),LogisticRegression(C=0.3,max_iter=3000))
def cv(X,fn,mk,yy=y,avg=False):
    Xt,yt,gt=X[trm],yy[trm],ids[trm]; P=np.empty((len(yt),3))
    for a,b in GroupKFold(5).split(Xt,yt,gt): P[b]=fn(mk,Xt[a],yt[a],Xt[b])
    if avg: P=pd.DataFrame(P).groupby(gt).transform('mean').to_numpy()
    tb=np.digitize(y[trm],cuts); pb=P.argmax(1)
    bal=np.mean([(pb[tb==k]==k).mean() for k in range(3)]); acc=(pb==tb).mean()
    return acc,bal,log_loss(tb,np.clip(P,1e-6,1)),(np.abs(pb-tb)==2).mean()
print('3범위 학습 안 교차검증: 정확 / 범위별 고르게 / 확률 품질(logloss, 낮을수록 좋음) / 끝↔끝')
def show(name,r): print(f'  {name:40s} {r[0]:.0%} / {r[1]:.0%} / {r[2]:.3f} / {r[3]:.1%}')
for sk,X in SETS.items(): show(sk+' · RF누적',cv(X,cum,RF))
X=SETS['기본(근적외선5+색4+지름)']
for mn,(fn,mk) in {'RF 직접':(direct,RF),'RF 직접 균형가중':(direct,RFb),'ExtraTrees 누적':(cum,ET),'GBoost 누적':(cum,GB),'로지스틱 누적':(cum,LG),'RF 회귀→범위':(reg,None)}.items():
    show('기본 · '+mn,cv(X,fn,mk))
show('기본 · RF누적 · 정답=디지털·아날로그 평균',cv(X,cum,RF,yy=y_avg))
show('기본 · RF누적 · 세 번 재서 평균',cv(X,cum,RF,avg=True))

print('\n몇 번 재서 평균하면 되나 (기본 · RF누적, 학습 안 교차검증)')
Xt,yt,gt=X[trm],y[trm],ids[trm]; P=np.empty((len(yt),3))
for a,b in GroupKFold(5).split(Xt,yt,gt): P[b]=cum(RF,Xt[a],yt[a],Xt[b])
dt=fr.distance_mm.to_numpy()[trm]; tb=np.digitize(yt,cuts)
import itertools
for combo in [(50,),(70,),(90,),(50,70),(70,90),(50,90),(50,70,90)]:
    m=np.isin(dt,combo); Pd=pd.DataFrame(P[m]).groupby(gt[m]).mean(); tt=pd.Series(tb[m]).groupby(gt[m]).first()
    pb=Pd.to_numpy().argmax(1); tv=tt.loc[Pd.index].to_numpy()
    print(f'  {"·".join(str(c//10) for c in combo)+"cm":10s} 정확 {(pb==tv).mean():.0%}  범위별 {np.mean([(pb[tv==k]==k).mean() for k in range(3)]):.0%}  끝↔끝 {(np.abs(pb-tv)==2).mean():.1%}')
print('\n=== 검증 60개 한 번 확인 (기본 · RF누적)')
te=~trm; Pv=cum(RF,X[trm],y[trm],X[te]); tbv=np.digitize(y[te],cuts); gv=ids[te]
for name,PP,TT in [('한 번 측정',Pv,tbv),('세 번 재서 평균',pd.DataFrame(Pv).groupby(gv).mean().to_numpy(),pd.Series(tbv).groupby(gv).first().to_numpy())]:
    pb=PP.argmax(1); print(f'  {name}: 정확 {(pb==TT).mean():.0%} (찍기 {np.bincount(TT).max()/len(TT):.0%}) 범위별 {[f"{(pb[TT==k]==k).mean():.0%}" for k in range(3)]} 끝↔끝 {(np.abs(pb-TT)==2).mean():.1%}')
    print(pd.crosstab(pd.Series(TT,name='실제'),pd.Series(pb,name='판정')).to_string())
