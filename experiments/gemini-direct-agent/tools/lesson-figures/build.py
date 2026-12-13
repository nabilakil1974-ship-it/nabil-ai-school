import json,re
from rdkit import Chem
import make_figs as M
F=json.load(open('figs.json')); F2=json.load(open('figs2.json'))
F['propanal']={'svg':M.svg(Chem.MolFromSmiles('CCC=O'),'aldehyde')}
F2['propanone']={'svg':F['ketone']['svg']}
SUB=str.maketrans('0123456789','₀₁₂₃₄₅₆₇₈₉')
G={
 'alcohol':('Alcohol','الكحولات','R–OH','#f28c8c','فيها مجموعة الهيدروكسيل <span class="f">–OH</span> مرتبطة بذرّة كربون <b>مشبعة</b> (كل روابطها أحادية).',
   ['اسمها بالإنكليزية ينتهي بـ <span class="en">-ol</span>: <span class="en">methanol, ethanol, propanol</span>.','الإيثانول هو الكحول الموجود في المعقّمات ويستعمل كمذيب ووقود.'],
   'الـ <span class="f">–OH</span> هنا ليست أيون الهيدروكسيد <span class="f">OH⁻</span>؛ الكحول ليس قاعدة مثل NaOH.'),
 'ether':('Ether','الإيثرات','R–O–R′','#fdb86b','ذرّة أوكسجين واحدة تربط بين ذرّتَي كربون، ولا يوجد <span class="f">H</span> على الأوكسجين.',
   ['مثال: <span class="en">methoxymethane (dimethyl ether)</span> و <span class="en">ethoxyethane (diethyl ether)</span> الذي كان يُستعمل قديماً كمخدّر.'],
   'إذا كان أحد الكربونين المجاورين للأوكسجين يحمل <span class="f">=O</span> فالمركّب ليس إيثراً، بل إستر.'),
 'aldehyde':('Aldehyde','الألدهيدات','R–CHO','#73d9bf','مجموعة الكربونيل <span class="f">C=O</span> وذرّة كربونها مرتبطة بذرّة <span class="f">H</span>، لذلك تكون دائماً في <b>طرف</b> السلسلة.',
   ['اسمها ينتهي بـ <span class="en">-al</span>: <span class="en">methanal, ethanal, propanal</span>.','الميثانال (الفورمالديهيد) يستعمل لحفظ العيّنات في المختبر.'],
   'اكتبها <span class="f">–CHO</span> وليس <span class="f">–COH</span>: الـ H مرتبطة بالكربون وليس بالأوكسجين.'),
 'ketone':('Ketone','الكيتونات','R–CO–R′','#73d9bf','مجموعة الكربونيل <span class="f">C=O</span> وذرّة كربونها مرتبطة بذرّتَي كربون، لذلك تكون <b>داخل</b> السلسلة.',
   ['اسمها ينتهي بـ <span class="en">-one</span>: <span class="en">propanone, butanone</span>.','البروبانون (الأسيتون) هو مزيل طلاء الأظافر.'],
   'أصغر كيتون فيه 3 ذرّات كربون، لأن الكربونيل يحتاج كربوناً على كل جهة.'),
 'acid':('Carboxylic acid','الأحماض الكربوكسيلية','R–COOH','#8cbff9','مجموعة الكربوكسيل <span class="f">–COOH</span>: ذرّة كربون واحدة تحمل <span class="f">=O</span> و <span class="f">–OH</span> معاً.',
   ['اسمها ينتهي بـ <span class="en">-oic acid</span>: <span class="en">methanoic acid, ethanoic acid</span>.','حمض الإيثانويك (الأسيتيك) هو الذي يعطي الخلّ طعمه الحامض.'],
   'كلمة «كربوكسيل» = كربونيل <span class="f">C=O</span> + هيدروكسيل <span class="f">OH</span> على نفس الكربون. الـ <span class="f">C=O</span> وحدها اسمها كربونيل وليست كربوكسيل.'),
 'ester':('Ester','الإسترات','R–COO–R′','#8cbff9','كربون يحمل <span class="f">=O</span> ومرتبط بأوكسجين، وهذا الأوكسجين مرتبط بسلسلة كربونية أخرى.',
   ['يُسمّى من جزأين: الجزء القادم من الكحول (<span class="en">ethyl</span>) ثم الجزء القادم من الحمض (<span class="en">ethanoate</span>).','كثير من الإسترات لها روائح فاكهية، وتستعمل في العطور والنكهات.'],
   'في الاسم <span class="en">ethyl ethanoate</span> يأتي الكحول أولاً، لكن في الصيغة <span class="f">CH₃–COO–CH₂–CH₃</span> يأتي جزء الحمض أولاً.'),
 'amine':('Amine','الأمينات','R–NH₂','#cc9ef2','ذرّة نيتروجين مرتبطة بسلسلة كربونية، والكربون المرتبط بها <b>لا</b> يحمل <span class="f">=O</span>.',
   ['اسمها ينتهي بـ <span class="en">-amine</span>: <span class="en">methanamine (methylamine), ethanamine</span>.','للأمينات البسيطة رائحة تشبه رائحة السمك.'],
   'الصيغة <span class="f">R–NH₂</span> هي الأمين الأوّلي. قد يرتبط النيتروجين بسلسلتين أو ثلاث (<span class="f">R–NH–R′</span>) ويبقى أميناً.'),
 'amide':('Amide','الأميدات','R–CONH₂','#8cbff9','مجموعة الكربونيل <span class="f">C=O</span> وكربونها مرتبط مباشرة بذرّة نيتروجين.',
   ['اسمها ينتهي بـ <span class="en">-amide</span>: <span class="en">ethanamide (acetamide)</span>.','الرابطة الأميدية هي التي تربط الأحماض الأمينية في البروتينات.'],
   'وجود <span class="f">NH₂</span> لا يكفي لتقول أمين: انظر هل الكربون المجاور يحمل <span class="f">=O</span>.'),
}
def card(k):
    en,ar,gen,col,desc,pts,trap=G[k]; f=F[k]
    return f'''<article class="grp" id="{k}"><div class="head"><h3><span class="en">{en}</span> · {ar}</h3><span class="gen">{gen}</span></div>
<div class="row"><div><p>{desc}</p><ul>{''.join('<li>'+p+'</li>' for p in pts)}</ul></div>
<div><div class="fig" style="border-top:6px solid {col}">{f['svg']}</div><p class="cap"><span class="en">{f['name']}</span> · <span class="f">{f['condensed']}</span></p><p class="chk">✓ RDKit: {f['formula'].translate(SUB)}</p></div></div>
<div class="trap">👀 <b>انتبه:</b> {trap}</div></article>'''
t=open('template.html').read()
t=re.sub(r'\{\{groups:([a-z,]+)\}\}',lambda m:''.join(card(k) for k in m.group(1).split(',')),t)
t=re.sub(r'\{\{fig:(\w+)\}\}',lambda m:'<div class="fig">'+F[m.group(1)]['svg']+'</div>',t)
t=re.sub(r'\{\{fig2:(\w+)\}\}',lambda m:'<div class="fig">'+F2[m.group(1)]['svg']+'</div>',t)
assert '{{' not in t
# RDKit SVGs carry fixed width/height; let CSS size them
t=re.sub(r"(<svg[^>]*?) width='\d+px' height='\d+px'",r"\1",t)
open('functional-groups.html','w').write(t); print(len(t))
