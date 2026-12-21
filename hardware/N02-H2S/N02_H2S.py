"""N02 · Bambu Lab H2S / one-plate print model in millimetres.

Python 3.12. Install with: python -m pip install cadquery==2.8.0 trimesh==5.2.5
Run: python N02_H2S.py
Produces STEP, print-oriented STL and geometry-only 3MF. No printer commands.
"""
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
import cadquery as cq
import trimesh as tm
import itertools

OUT=Path(__file__).resolve().parent / 'build'
STL=OUT/'STL_mm'
STL.mkdir(parents=True,exist_ok=True)

def block(x,y,z,w,d,h,r=0,top=0,bot=0):
    a=cq.Workplane("XY").box(w,d,h,centered=(True,True,False))
    if r: a=a.edges("|Z").fillet(r)
    if top: a=a.faces(">Z").edges().chamfer(top)
    if bot: a=a.faces("<Z").edges().chamfer(bot)
    return a.translate((x,y,z))
def bar(x,y,z,d,h):
    return cq.Workplane("XY").circle(d/2).extrude(h).translate((x,y,z))
def cross(x,z,y,d,h):
    return cq.Workplane("XZ").circle(d/2).extrude(h).translate((x,y,z))
def slot(x,y,z,length,width,height,angle=90):
    return cq.Workplane("XY").slot2D(length,width,angle).extrude(height).translate((x,y,z))
def socket(z,h,zs):
    a=block(0,40,z,60,34,h,7,1,1).cut(block(0,40,z-1,48.7,22.7,h+2,4.35))
    for ht in zs:
        for x in (-16,16): a=a.cut(cross(x,ht,62,4.6,44))
    return a
mounts=[(x,y) for x in (-39,19) for y in (-45.5,3.5)]
feet=[(x,y) for x in (-50.5,50.5) for y in (-55.5,13.5)]
def shoe():
    a=block(0,0,0,158,140,8,14,1.6,.6)
    for x,y in mounts:
        a=a.union(bar(x,y,8,5.8,8)).cut(bar(x,y,-1,2.9,19)).cut(bar(x,y,-1,6.6,4))
    for x,y in feet:
        a=a.cut(bar(x,y,-1,3.5,12)).cut(bar(x,y,-1,7,4.5))
    for x in (-66,66):
        for y in (-51,51): a=a.cut(slot(x,y,-1,18,5.6,11))
    for x in (-28,-19,-10,-1,8,29,37): a=a.cut(slot(x,-21,-1,34,4.8,11))
    for x in (-49,49):
        for dx in (-5,5): a=a.cut(slot(x+dx,39,-1,19,4.5,11))
    return a.union(socket(8,34,[24]))
def cover():
    a=block(0,-21,44,114,82,4,7,.6,.8)
    for x,y in feet: a=a.union(bar(x,y,8,10.5,36)).cut(bar(x,y,7,3.5,43))
    for i in range(-5,6):
        a=a.cut(slot(i*8.5,-21,43,52-1.15*abs(i)**2,4.8,6,77))
    return a
def mast():
    a=block(0,40,8,48,22,131.5,4,.65,.65)
    for h in (24,123.5):
        for x in (-16,16): a=a.cut(cross(x,h,57,4.6,36))
    # 45 degree ends print as a self-supporting opening, also a tie point.
    for z in (57.75,89.75):
        loop=[(0,z-13.5),(11,z-2.5),(11,z+2.5),(0,z+13.5),(-11,z+2.5),(-11,z-2.5)]
        a=a.cut(cq.Workplane('XZ').polyline(loop).close().extrude(30).translate((0,55,0)))
    return a
def deck():
    a=block(0,23,271,102,86,6,10,.5,1.5)
    for x in (-41,41):
        for y in (14,42): a=a.cut(slot(x,y,270,19,5,9))
    return a.union(socket(237,34,[255]))
ink='#233B50'; light='#BCD0DA'; orange='#F57938'; blue='#206E85'
m=mast()
items=[('01_Base',shoe(),ink),('02_Pi_guard',cover(),blue),('03_Post_A',m,light),('03_Post_B',m.translate((0,0,131.5)),light),('04_Collar',socket(107.5,64,[123.5,155.5]),orange),('05_Camera_deck',deck(),ink)]
def color(h):
    return cq.Color(*[int(h[i:i+2],16)/255 for i in (1,3,5)],1.)
def assembly(items,name):
    a=cq.Assembly(name=name)
    for part,shape,c in items: a.add(shape,name=part,color=color(c))
    return a
def printshape(p,flip=False):
    if flip: p=p.rotate((0,0,0),(1,0,0),180)
    b=p.val().BoundingBox()
    return p.translate((-b.center.x,-b.center.y,-b.zmin))
def savepart(p,label):
    path=STL/(label+'.stl')
    cq.exporters.export(p,str(path),tolerance=.03,angularTolerance=.13)
    mesh=tm.load_mesh(path)
    assert mesh.is_volume and mesh.is_watertight and len(mesh.split())==1 and abs(mesh.bounds[0,2])<.0001,label
    assert abs(p.val().Volume()/mesh.volume-1)<.002
    return [label,mesh.extents.round(2).tolist(),round(mesh.volume/1000,2)]
def main():
    report=[]
    for i,(n,p,c) in enumerate(items):
        assert len(p.solids().vals())==1 and p.val().isValid(),n
        if i!=3: report.append(savepart(printshape(p,i in (1,5)),n if i!=2 else '03_Post_PRINT_TWO'))
    for (n,p,_),(k,q,_) in itertools.combinations(items,2):
        assert p.val().intersect(q.val()).Volume()<.001,(n,k)
    print('Print checks',report,flush=True)
    assembly(items,"N02").export(str(OUT/'N02_Tower.step'))
    check=cq.importers.importStep(str(OUT/'N02_Tower.step'))
    assert len(check.solids().vals())==6 and all(s.isValid() for s in check.solids().vals())
    # Low-cost fit test before printing full sized parts.
    test_a=block(-36,0,0,60,34,7,7).cut(block(-36,0,-1,48.7,22.7,10,4.35))
    test_b=block(28,0,0,48,22,7,4,.65,.65).cut(block(28,0,-1,40,14,10,2))
    for a,l in [(test_a,'Test_socket'),(test_b,'Test_post')]:
        cq.exporters.export(printshape(a),str(STL/(l+'.stl')),tolerance=.025,angularTolerance=.13)
        assert tm.load_mesh(STL/(l+'.stl')).is_volume
    write_plates(STL,OUT)

BED = (340,320,340)
# Item label, STL stem, centre X, centre Y. All meshes rest on Z=0.
MAIN = [
    ('01_Base','01_Base',104,108),
    ('02_Pi_guard','02_Pi_guard',260,79),
    ('03_Post_A','03_Post_PRINT_TWO',57,229),
    ('03_Post_B','03_Post_PRINT_TWO',124,229),
    ('04_Collar','04_Collar',264,258),
    ('05_Camera_deck','05_Camera_deck',260,180),
]
TEST = [('Test_socket','Test_socket',134,160), ('Test_post','Test_post',206,160)]

def plate(stl, destination, layout):
    # Plain 3MF core, no process/filament overrides or hardware G-code.
    content_types = ('<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/></Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
    xml = ['<?xml version="1.0" encoding="UTF-8"?>',
        '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">',
        f'<metadata name="Title">{destination.stem}</metadata>', '<resources>']
    build = []
    rects = []
    for i,(name,stem,x,y) in enumerate(layout,1):
        m = tm.load_mesh(stl/(stem+'.stl'))
        assert m.is_volume and m.is_watertight and len(m.split())==1
        m.apply_translation([-m.bounds[:,0].mean(),-m.bounds[:,1].mean(),-m.bounds[0,2]])
        (u,v,_),(w,h,z)=m.bounds
        rect=(x+u,y+v,x+w,y+h)
        assert rect[0]>10 and rect[1]>10 and rect[2]<BED[0]-10 and rect[3]<302 and z<BED[2]
        for a,b,c,d in rects:
            assert max(rect[0]-c,rect[1]-d,a-rect[2],b-rect[3])>=16
        rects.append(rect)
        xml.append(f'<object id="{i}" name="{name}" type="model"><mesh><vertices>')
        xml.extend('<vertex x="%.8f" y="%.8f" z="%.8f"/>'%tuple(row) for row in m.vertices)
        xml.append('</vertices><triangles>')
        xml.extend('<triangle v1="%d" v2="%d" v3="%d"/>'%tuple(row) for row in m.faces)
        xml.append('</triangles></mesh></object>')
        build.append(f'<item objectid="{i}" transform="1 0 0 0 1 0 0 0 1 {x} {y} 0"/>')
    xml.extend(['</resources><build>',*build,'</build></model>'])
    with ZipFile(destination,'w',compression=ZIP_DEFLATED,compresslevel=8) as f:
        f.writestr('[Content_Types].xml',content_types)
        f.writestr('_rels/.rels',rels)
        f.writestr('3D/3dmodel.model',chr(10).join(xml))
    print(destination, len(build),'objects')

def write_plates(stl,destination):
    plate(stl,destination/'01_H2S_Fit_Test.3mf',TEST)
    plate(stl,destination/'02_H2S_N02_Tower.3mf',MAIN)

if __name__=='__main__':
    main()
