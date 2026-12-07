// Coverage shader. For a surface point P it asks, per sensor: inside the FOV? hidden behind the truck/rig (cube depth map from the sensor)?
export const VERT = `varying vec3 vWP; void main(){ vWP=(modelMatrix*vec4(position,1.0)).xyz; gl_Position=projectionMatrix*viewMatrix*vec4(vWP,1.0); }`;
export const FRAG = `
precision highp float; precision highp samplerCube;
uniform sampler2D uRoi; uniform vec4 uRoiRect;
uniform int uMode; uniform int uSurf; uniform float uH; uniform float uAlpha;
uniform vec3 uLP[2]; uniform mat3 uLR[2]; uniform float uLon[2]; uniform float uLmin[2]; uniform float uLmax[2];
uniform float uPe[40]; uniform float uMv0; uniform float uMv1; uniform samplerCube uLc0; uniform samplerCube uLc1;
uniform vec3 uCP[6]; uniform mat3 uCR[6]; uniform float uCon[6]; uniform float uCtH[6]; uniform float uCtV[6]; uniform float uCzmin[6]; uniform float uCzmax[6];
uniform samplerCube uCc0; uniform samplerCube uCc1; uniform samplerCube uCc2; uniform samplerCube uCc3; uniform samplerCube uCc4; uniform samplerCube uCc5;
varying vec3 vWP;
float lcube(int i, vec3 d){ return i==0 ? textureCube(uLc0,d).r : textureCube(uLc1,d).r; }
float ccube(int i, vec3 d){ if(i==0) return textureCube(uCc0,d).r; if(i==1) return textureCube(uCc1,d).r; if(i==2) return textureCube(uCc2,d).r; if(i==3) return textureCube(uCc3,d).r; if(i==4) return textureCube(uCc4,d).r; return textureCube(uCc5,d).r; }
bool hidden(float r, float d){ return r>0.0 && r < d-0.05-0.006*d; }
// 0 covered, 1 hidden behind the vehicle/rig (car shadow), 2 outside vertical FOV / range, 3 sensor absent
int lidarState(int i, vec3 Pb, vec3 Pt){
  if(uLon[i]<0.5) return 3;
  vec3 S=uLP[i]; mat3 Rt=transpose(uLR[i]); vec3 db=Rt*(Pb-S), dt=Rt*(Pt-S); float rb=length(db), rt=length(dt);
  float eb=asin(clamp(db.z/rb,-1.0,1.0)), et=asin(clamp(dt.z/rt,-1.0,1.0)); float lo=min(eb,et), hi=max(eb,et);
  if(max(rb,rt)<uLmin[i] || min(rb,rt)>uLmax[i]) return 2;
  bool inF=false; bool isflat=abs(et-eb)<1e-7;
  if(i==0){
    for(int k=0;k<40;k++){ float e=uPe[k]; if(e>=lo && e<=hi){ inF=true; float t=isflat?0.5:(e-eb)/(et-eb); vec3 Q=mix(Pb,Pt,clamp(t,0.0,1.0)); vec3 v=Q-S; float d=length(v); if(!hidden(lcube(i,v/d),d)) return 0; } }
  } else {
    float a=max(lo,uMv0), b=min(hi,uMv1);
    if(a<=b){ inF=true; for(int k=0;k<3;k++){ float e=mix(a,b,float(k)*0.5); float t=isflat?0.5:(e-eb)/(et-eb); vec3 Q=mix(Pb,Pt,clamp(t,0.0,1.0)); vec3 v=Q-S; float d=length(v); if(!hidden(lcube(i,v/d),d)) return 0; } }
  }
  return inF?1:2;
}
int camSample(int i, vec3 Q){
  vec3 C=uCP[i]; vec3 v=Q-C; vec3 p=transpose(uCR[i])*v; float x=p.x;
  if(x<uCzmin[i] || x>uCzmax[i]) return 2; if(abs(p.y)>x*uCtH[i] || abs(p.z)>x*uCtV[i]) return 2;
  float d=length(v); return hidden(ccube(i,v/d),d)?1:0;
}
int camState(int i, vec3 P){
  if(uCon[i]<0.5) return 3; if(uSurf==1) return camSample(i,P);
  int b=camSample(i,vec3(P.xy,0.05)); if(b==0) return 0; b=min(b,camSample(i,vec3(P.xy,uH*0.5))); if(b==0) return 0; return min(b,camSample(i,vec3(P.xy,uH)));
}
void main(){
  vec3 P=vWP; vec3 Pb, Pt;
  if(uSurf==0 && uMode!=5){ vec2 uv=(P.xy-uRoiRect.xy)/uRoiRect.zw; if(uv.x<0.0||uv.y<0.0||uv.x>1.0||uv.y>1.0|| texture2D(uRoi,uv).r<0.5) discard; }
  if(uSurf==0){ Pb=vec3(P.xy,0.02); Pt=vec3(P.xy,max(uH,0.03)); } else { Pb=P-vec3(0.0,0.0,0.05); Pt=P+vec3(0.0,0.0,0.05); }
  int sp=lidarState(0,Pb,Pt), sm=lidarState(1,Pb,Pt); bool cp=sp==0, cm=sm==0; vec4 col;
  if(uMode==0){
    if(cp&&cm) col=vec4(0.25,0.9,0.35,uAlpha); else if(cp) col=vec4(0.15,0.65,1.0,uAlpha); else if(cm) col=vec4(1.0,0.62,0.12,uAlpha);
    else if(sp==1||sm==1) col=vec4(0.92,0.1,0.1,min(1.0,uAlpha+0.25)); else col=vec4(0.08,0.08,0.1,uAlpha*0.9);
  } else if(uMode==1||uMode==2){
    int s = uMode==1 ? sp : sm; vec3 c0 = uMode==1 ? vec3(0.15,0.65,1.0) : vec3(1.0,0.62,0.12);
    if(s==0) col=vec4(c0,uAlpha*0.6); else if(s==1) col=vec4(0.95,0.05,0.05,0.9); else col=vec4(0.08,0.08,0.1,uAlpha*0.9);
  } else {
    int nc=0, nh=0; for(int i=0;i<6;i++){ int s=camState(i,P); if(s==0) nc++; else if(s==1) nh++; }
    bool camCov=nc>0;
    if(uMode==3){ if(nc>=2) col=vec4(0.1,0.85,0.3,uAlpha+0.1); else if(nc==1) col=vec4(0.55,0.9,0.35,uAlpha); else if(nh>0) col=vec4(0.92,0.1,0.1,min(1.0,uAlpha+0.25)); else col=vec4(0.08,0.08,0.1,uAlpha*0.9); }
    else if(uMode==4){ if(cp||cm||camCov) col=vec4(0.2,0.85,0.35,uAlpha*0.35); else col=vec4(0.95,0.08,0.08,min(1.0,uAlpha+0.3)); }
    else { col=vec4((cp||cm)?0.0:1.0, (cp||cm||camCov)?0.0:1.0, 0.0, 1.0); }
  }
  gl_FragColor=col;
}`;
