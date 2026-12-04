"""파장 지표 분석(model/파장_메모.md). 사용: python -X utf8 model/파장_분석.py [캡스톤 폴더, 기본: 이 파일의 상위 폴더]"""
import sys, numpy as np, pandas as pd, warnings; warnings.filterwarnings('ignore')
import os; ROOT=sys.argv[1] if len(sys.argv)>1 else os.path.join(os.path.dirname(os.path.abspath(__file__)),'..'); sys.path.insert(0, os.path.join(ROOT,'model')); import brix as B
from sklearn.linear_model import RidgeCV
from sklearn.ensemble import RandomForestRegressor
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.model_selection import GroupKFold
d=os.path.join(ROOT,'데이터셋')
df=B.load(d+'/측정.csv', d+'/당도.csv'); val=B.split_fruits(df)
fr=B.reflectance(df[(df.kind=='white')|(df.light=='실내등')], B.CHANNELS)
fr['id']=fr.fruit_id.astype(str); trm=~fr.id.isin(val).to_numpy()
lr=lambda a,b: np.log(np.clip(fr[f'r_{a}'],1e-3,None)/np.clip(fr[f'r_{b}'],1e-3,None))   # LED 반사율 비(기준판 보정)
lo=lambda a,b: np.log(np.clip(fr[f'off_{a}'],0.5,None)/np.clip(fr[f'off_{b}'],0.5,None)) # 실내등 아래 껍질 색 비
NIRI={
 '당(C-H, ~910nm) 900/810': lr(900,810),
 '수분(O-H, ~970nm 어깨) 940/810': lr(940,810),
 '당 대 수분 900/940': lr(900,940),
 '과피 엽록소(적색 경계) 730/810': lr(730,810),
 '적색 경계 기울기 760/810': lr(760,810),
}
COLI={
 '엽록소(670–680 흡수) off680/610': lo(680,610),
 '카로티노이드(450–490 흡수) off460/610': lo(460,610),
 '녹색 대 주황 off560/610': lo(560,610),
 '주황 진하기 off585/610': lo(585,610),
}
y=fr.brix.to_numpy(float); ids=fr.id.to_numpy()
dia=fr.diameter_mm.to_numpy(float); ld=np.log(fr.distance_mm.to_numpy(float))
print('지표별 당도와의 상관(학습 240개, 한 번 측정 / 과일별 세 거리 평균)')
for k,v in {**NIRI,**COLI}.items():
    v=v.to_numpy(); t=trm
    avg=pd.Series(v[t]).groupby(ids[t]).mean(); yy=pd.Series(y[t]).groupby(ids[t]).first()
    # 같은 귤 세 거리 흔들림 vs 귤 사이 차이
    within=pd.Series(v[t]).groupby(ids[t]).std().mean(); between=avg.std()
    print(f'  {k:34s} 상관 {np.corrcoef(v[t],y[t])[0,1]:+.2f} / {np.corrcoef(avg,yy)[0,1]:+.2f}   귤사이차이÷같은귤흔들림 {between/within:.1f}')
def cv(X,mk):
    Xt,yt,gt=X[trm],y[trm],ids[trm]; p=np.empty_like(yt)
    for a,b in GroupKFold(5).split(Xt,yt,gt): p[b]=mk().fit(Xt[a],yt[a]).predict(Xt[b])
    return np.sqrt(np.mean((p-yt)**2))
ridge=lambda:make_pipeline(StandardScaler(),RidgeCV(alphas=np.logspace(-2,4,30)))
rf=lambda:RandomForestRegressor(300,min_samples_leaf=5,max_features=0.5,random_state=0,n_jobs=-1)
base=np.sqrt(np.mean((y[trm]-y[trm].mean())**2))
N=np.column_stack(list(NIRI.values())); Cc=np.column_stack(list(COLI.values()))
sets={'지름만':dia[:,None],'근적외선 지표+거리+지름':np.column_stack([N,ld,dia]),
      '색 지표+지름':np.column_stack([Cc,dia]),'근적외선+색 지표+거리+지름':np.column_stack([N,Cc,ld,dia])}
print(f'\n학습 안 교차검증 (찍기 {base:.3f})')
for k,X in sets.items():
    for mn,mk in [('직선',ridge),('랜덤포레스트',rf)]:
        r=cv(X,mk); print(f'  {k:26s} {mn:8s} {r:.3f} ({r/base-1:+.1%})')

print('\n거리 영향을 뺀 뒤(거리별 평균을 빼고) 귤사이차이÷같은귤흔들림, 그리고 암실(같은 자리 3회)')
dk=B.reflectance(df[(df.kind=='white')|(df.light=='암실')], B.CHANNELS); dk['id']=dk.fruit_id.astype(str)
dist=fr.distance_mm.to_numpy()
for (a,b),k in zip([(900,810),(940,810),(900,940),(730,810),(760,810)],NIRI):
    v=lr(a,b).to_numpy()
    for dd in [50,70,90]: m=dist==dd; v[m]=v[m]-v[m].mean()
    s=pd.Series(v); w=s.groupby(ids).std().mean(); bt=s.groupby(ids).mean().std()
    vd=np.log(dk[f'r_{a}']/dk[f'r_{b}']); wd=vd.groupby(dk.id).std().mean(); bd=vd.groupby(dk.id).mean().std()
    print(f'  {k:34s} 실내등(거리 보정) {bt/w:.1f}   암실 {bd/wd:.1f}   거리별 평균 {[round(float(lr(a,b)[fr.distance_mm==dd].mean()),3) for dd in [50,70,90]]}')

print('\n거리 보정한 근적외선 지표와 당도 상관(학습, 과일 평균) / 암실 30개')
for (a,b),k in zip([(900,810),(940,810),(900,940),(730,810),(760,810)],NIRI):
    v=lr(a,b).to_numpy().copy()
    for dd in [50,70,90]: m=dist==dd; v[m]=v[m]-v[m].mean()
    av=pd.Series(v[trm]).groupby(ids[trm]).mean(); yy=pd.Series(y[trm]).groupby(ids[trm]).first()
    vd=np.log(dk[f'r_{a}']/dk[f'r_{b}']).groupby(dk.id).mean(); yd=dk.brix.groupby(dk.id).first()
    print(f'  {k:34s} {np.corrcoef(av,yy)[0,1]:+.2f}   암실 {np.corrcoef(vd,yd)[0,1]:+.2f}')
print('\n=== 검증 60개 한 번 확인: 근적외선+색 지표+거리+지름, 랜덤포레스트')
X=sets['근적외선+색 지표+거리+지름']; te=~trm
m=rf().fit(X[trm],y[trm]); p=m.predict(X[te]); yv=y[te]
g=np.sqrt(np.mean((yv-y[trm].mean())**2)); r=np.sqrt(np.mean((p-yv)**2))
print(f'RMSE {r:.3f} vs 찍기 {g:.3f} ({r/g-1:+.1%}), 상관 {np.corrcoef(p,yv)[0,1]:.2f}')
print('중요도',dict(zip(list(NIRI)+list(COLI)+['거리','지름'],m.feature_importances_.round(3))))
