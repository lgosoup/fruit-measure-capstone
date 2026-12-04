"""수확 판정(기준 당도 이상/미만) 분석. 사용: python -X utf8 model/수확판정_분석.py <캡스톤 폴더>"""
import sys, os, numpy as np, pandas as pd, warnings; warnings.filterwarnings('ignore')
ROOT=sys.argv[1]; sys.path.insert(0, os.path.join(ROOT,'model')); import brix as B
from sklearn.linear_model import LogisticRegressionCV
from sklearn.ensemble import RandomForestClassifier
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.model_selection import GroupKFold
d=os.path.join(ROOT,'데이터셋')
df=B.load(d+'/측정.csv', d+'/당도.csv'); val=B.split_fruits(df)
fr=B.reflectance(df[(df.kind=='white')|(df.light=='실내등')], B.CHANNELS); fr['id']=fr.fruit_id.astype(str)
trm=~fr.id.isin(val).to_numpy(); y=fr.brix.to_numpy(float); ids=fr.id.to_numpy()
dist=fr.distance_mm.to_numpy()
def lr(a,b):  # LED 비율, 거리별 고정 곡선 보정(학습 귤로 구한 거리별 평균을 뺌)
    v=np.log(np.clip(fr[f'r_{a}'],1e-3,None)/np.clip(fr[f'r_{b}'],1e-3,None)).to_numpy()
    for dd in [50,70,90]: m=dist==dd; v[m]-=v[m&trm].mean()
    return v
lo=lambda a,b: np.log(np.clip(fr[f'off_{a}'],0.5,None)/np.clip(fr[f'off_{b}'],0.5,None)).to_numpy()
N=np.column_stack([lr(900,810),lr(940,810),lr(900,940),lr(730,810),lr(760,810)])
C=np.column_stack([lo(680,610),lo(460,610),lo(560,610),lo(585,610)])
dia=fr.diameter_mm.to_numpy(float)[:,None]
sets={'근적외선+지름':np.hstack([N,dia]),'근적외선+색+지름':np.hstack([N,C,dia])}
mods={'로지스틱':lambda:make_pipeline(StandardScaler(),LogisticRegressionCV(Cs=20,max_iter=2000)),
      '랜덤포레스트':lambda:RandomForestClassifier(400,min_samples_leaf=5,max_features=0.5,random_state=0,n_jobs=-1)}
print('학습 당도 분포 3등분 경계:',np.round(np.quantile(pd.Series(y[trm]).groupby(ids[trm]).first(),[1/3,2/3]),1))
def evalp(prob,lab):
    acc=((prob>=.5)==lab).mean(); maj=max(lab.mean(),1-lab.mean())
    bal=0.5*(((prob>=.5)&lab).sum()/lab.sum()+((prob<.5)&~lab).sum()/(~lab).sum())
    conf=np.abs(prob-.5)>=.2  # 확실할 때만 판정(나머지는 '보류: 다시 재기')
    ca=((prob[conf]>=.5)==lab[conf]).mean() if conf.any() else np.nan
    return acc,maj,bal,conf.mean(),ca
print('\n[학습 240개 안 교차검증] 기준 이상/미만 가르기')
for thr in [11.0,12.0,13.0]:
    lab=y>=thr
    for sk,X in sets.items():
        for mk,mf in mods.items():
            Xt,lt,gt=X[trm],lab[trm],ids[trm]; p=np.empty(len(lt))
            for a,b in GroupKFold(5).split(Xt,lt,gt): p[b]=mf().fit(Xt[a],lt[a]).predict_proba(Xt[b])[:,1]
            acc,maj,bal,cov,ca=evalp(p,lt)
            print(f'  {thr:4.1f} 이상 | {sk:12s} {mk:8s} 맞힘 {acc:.0%} (찍기 {maj:.0%}) 균형정확도 {bal:.0%} | 확실한 {cov:.0%}만 판정 시 {ca:.0%}')

print('\n[12 이상, 랜덤포레스트] 무엇이 기여하나 (학습 안 교차검증, 씨앗 5개 평균)')
lab=y>=12
cand={'지름만':dia,'근적외선만':N,'근적외선+지름':np.hstack([N,dia]),'색만':C,'근적외선+색+지름':np.hstack([N,C,dia])}
for sk,X in cand.items():
    bals=[];accs=[]
    for seed in range(5):
        Xt,lt,gt=X[trm],lab[trm],ids[trm]; p=np.empty(len(lt))
        for a,b in GroupKFold(5).split(Xt,lt,gt):
            p[b]=RandomForestClassifier(400,min_samples_leaf=5,max_features=0.5 if X.shape[1]>1 else 1.0,random_state=seed,n_jobs=-1).fit(Xt[a],lt[a]).predict_proba(Xt[b])[:,1]
        acc,maj,bal,_,_=evalp(p,lt); bals.append(bal); accs.append(acc)
    print(f'  {sk:14s} 맞힘 {np.mean(accs):.0%} 균형정확도 {np.mean(bals):.0%} (±{np.std(bals):.0%})')
print('\n=== 검증 60개 한 번 확인 (12 이상, 랜덤포레스트)')
te=~trm
for sk in ['근적외선+지름','근적외선+색+지름']:
    X=cand[sk]; m=RandomForestClassifier(400,min_samples_leaf=5,max_features=0.5,random_state=0,n_jobs=-1).fit(X[trm],lab[trm])
    p=m.predict_proba(X[te])[:,1]; lt=lab[te]
    acc,maj,bal,cov,ca=evalp(p,lt)
    pa=pd.Series(p).groupby(ids[te]).transform('mean').to_numpy(); acc2,_,bal2,cov2,ca2=evalp(pa,lt)
    print(f'  {sk:14s} 한 번 측정: 맞힘 {acc:.0%} (찍기 {maj:.0%}) 균형 {bal:.0%} | 확실한 {cov:.0%}만 판정 시 {ca:.0%}')
    print(f'  {"":14s} 3거리 평균: 맞힘 {acc2:.0%} 균형 {bal2:.0%} | 확실한 {cov2:.0%}만 판정 시 {ca2:.0%}')
    # 틀린 귤의 실제 당도
    wrong=(p>=.5)!=lt; print(f'  {"":14s} 틀린 측정의 실제 당도 중앙 {np.median(y[te][wrong]):.1f}, 12에서 ±0.5 안 비율 {np.mean(np.abs(y[te][wrong]-12)<=0.5):.0%}')
