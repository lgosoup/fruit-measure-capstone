"""거리에 따른 파장별 변화 분석(model/파장_메모.md 「거리의 의미」). 사용: python -X utf8 model/거리_분석.py <캡스톤 폴더>"""
import sys, os, numpy as np, pandas as pd, warnings; warnings.filterwarnings('ignore')
ROOT=sys.argv[1]; sys.path.insert(0, os.path.join(ROOT,'model')); import brix as B
d=os.path.join(ROOT,'데이터셋')
df=B.load(d+'/측정.csv', d+'/당도.csv'); val=B.split_fruits(df)
fr=B.reflectance(df[(df.kind=='white')|(df.light=='실내등')], B.NIR)
fr['id']=fr.fruit_id.astype(str)
ld=np.log(fr.distance_mm/70.0)
print('파장별: 거리 기울기(log 반사율 / log 거리), 귤마다 기울기 흩어짐, 직선으로 설명되는 정도')
rows=[]
for c in B.NIR:
    v=np.log(fr[f'r_{c}'])
    sl=[];r2=[]
    for i,g in fr.groupby('id'):
        x=ld[g.index].to_numpy(); yv=v[g.index].to_numpy()
        if len(x)<3: continue
        b=np.polyfit(x,yv,1); sl.append(b[0]); res=yv-np.polyval(b,x); r2.append(1-res.var()/yv.var() if yv.var()>0 else np.nan)
    sl=np.array(sl)
    # 거리별 평균 곡선의 모양: 5,7,9 cm 평균
    mm=[float(v[fr.distance_mm==dd].mean()) for dd in [50,70,90]]
    print(f'  {c}nm 기울기 평균 {sl.mean():+.2f}  귤 사이 흩어짐 {sl.std():.2f}  흩어짐/평균 {sl.std()/abs(sl.mean()):.0%}  직선 설명 {np.nanmedian(r2):.2f}  5·7·9cm 평균 log반사율 {np.round(mm,2)}')
    rows.append(sl)
S=np.array(rows).T
print('\n파장 간 기울기 상관(귤마다 기울기가 같이 움직이나)')
print(pd.DataFrame(S,columns=B.NIR).corr().round(2))
# 귤마다 기울기(거리 반응)가 당도와 관계?
ids=sorted(fr.id.unique(),key=int); 
brix=fr.groupby('id').brix.first(); dia=fr.groupby('id').diameter_mm.first()
sdf=pd.DataFrame(S,columns=[f's{c}' for c in B.NIR],index=[i for i,g in fr.groupby('id') if len(g)>=3])
tr=[i for i in sdf.index if i not in val]
print('\n귤마다 거리 기울기와 당도 상관(학습)', {c:round(np.corrcoef(sdf.loc[tr,f's{c}'],brix[tr])[0,1],2) for c in B.NIR})
print('귤마다 거리 기울기와 지름 상관', {c:round(np.corrcoef(sdf.loc[tr,f's{c}'],dia[tr])[0,1],2) for c in B.NIR})

print('\n거리에 따른 변화(같은 귤 안에서) 중 얼마가 설명되나')
L=np.column_stack([np.log(fr[f'r_{c}']) for c in B.NIR])
Lc=L-pd.DataFrame(L).groupby(fr.id.values).transform('mean').to_numpy()   # 같은 귤 평균 빼기 = 거리에 따른 변화만
tot=(Lc**2).sum()
A=Lc.copy()
for dd in [50,70,90]: m=(fr.distance_mm==dd).to_numpy(); A[m]-=Lc[m].mean(0)  # 파장별 고정 곡선 빼기
print(f'  파장별 고정 곡선(장치 특성)으로 설명: {1-(A**2).sum()/tot:.0%}')
Bm=A-A.mean(1,keepdims=True)  # 모든 파장에 같은 비율로 변하는 몫(귤·측정마다) 빼기
print(f'  + 모든 파장 공통 변화(밝기만 바뀜, 비율로 사라짐)까지: {1-(Bm**2).sum()/tot:.0%}')
print('  남은 것(파장마다 따로 흔들림) 파장별 크기 %:', {c:round(float(np.sqrt((Bm[:,j]**2).mean())*100),1) for j,c in enumerate(B.NIR)})
