"""Build the measured room_04 SVG; canvas corners equal the full SLAM extent."""
from pathlib import Path
from xml.etree.ElementTree import Element, SubElement, ElementTree
ROOT = Path(__file__).resolve().parents[1] / 'assets/classroom-demo'

def build():
    svg = Element('svg', xmlns='http://www.w3.org/2000/svg', width='975', height='1095', viewBox='0 0 975 1095')
    def rect(x,y,w,h,fill,stroke='none',radius=0):
        return SubElement(svg,'rect',x=str(round((x+1.19)*100,3)),y=str(round((9.06-y-h)*100,3)),width=str(w*100),height=str(h*100),fill=fill,stroke=stroke,rx=str(radius*100))
    def line(x1,y1,x2,y2,color,width=2,**extra):
        return SubElement(svg,'line',x1=str((x1+1.19)*100),y1=str((9.06-y1)*100),x2=str((x2+1.19)*100),y2=str((9.06-y2)*100),stroke=color,**{'stroke-width':str(width)},**extra)
    SubElement(svg,'rect',width='975',height='1095',fill='#e8edf2')
    rect(-.73,-.81,8.29,8.86,'#455261',radius=.04)
    rect(-.63,-.71,8.09,8.66,'#f4f0e7')
    # Sliding door at the measured left wall opening.
    rect(-.75,5.97,.14,1.28,'#e8edf2')
    line(-.64,5.97,-.64,7.25,'#69a6a5',5)
    line(-.74,5.97,-.55,5.97,'#455261',5)
    line(-.74,7.25,-.55,7.25,'#455261',5)
    # Right windows and bottom board.
    for y in [0.1,1.7,3.3,4.9,6.5]:
        line(7.49,y,7.49,y+1.1,'#a1c4ce',5)
    rect(1.55,-.68,4.1,.09,'#688f87')
    # 4-person and 5-person desk rows, exact dimensions in meters.
    for y in [5.74,4.29,2.84,1.39]:
        for x,w,seats in [(-.08,2.8,4),(3.99,3.1,5)]:
            for seat in range(seats):
                cx=x+(seat+.5)*w/seats
                rect(cx-.23,y+.45,.46,.4,'#4c5962',radius=.08)
            rect(x,y-.4,w,.8,'#ffffff','#b5bfc8',.04)
            for seat in range(1,seats):
                line(x+seat*w/seats,y-.37,x+seat*w/seats,y+.37,'#c3ccd2',1)
    rect(-.58,-.56,.47,1.9,'#dce7e8','#879ca5',.02)
    for y in [-.1,.35,.8]: line(-.58,y,-.11,y,'#a2b3bb',1.5)
    # Teacher desk under the five-person block.
    rect(5.0,-.24,2.0,.8,'#ffffff','#b5bfc8',.04)
    rect(5.74,-.64,.52,.38,'#4c5962',radius=.08)
    ROOT.mkdir(parents=True,exist_ok=True)
    ElementTree(svg).write(ROOT/'floorplan.svg',encoding='utf-8',xml_declaration=True)

if __name__=='__main__':build()
