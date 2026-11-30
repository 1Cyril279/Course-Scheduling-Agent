"""Deterministic baseline schema for fresh SQLite and PostgreSQL databases.

This migration contains a frozen, compressed DDL snapshot. It deliberately does
not import the live ORM metadata, so later model changes cannot rewrite history.
"""

from __future__ import annotations

import base64
import zlib

from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

_STATEMENT_BOUNDARY = "\n-- statement boundary --\n"
_SQLITE_DDL = (
    "c-rk<OLN>d5<bVjf|Zk9C09A#IF+j+PqNx|<Xu_WN=_&YiIEWTWssCS{`Cv+0pigBK~j=OvTxE5(@mhiuhD2UFem4m<BLsna"
    "s11>O;p8KMUhs~^Jm}XI3v;jj?Yj2d3^r-hu5!OL}%|WqO(8Vy*rAYeOJ?rd@k~_#ZN!#4QL`C{o^P7QOpRgNrG@4z2&MePJ"
    "iEM&zmywKL5}8>F>wqe?|Y^{1rW?$%|(%p1ph-RW<)oM)Eq^7EPXDwvS%Ee0HMtu4w9Q@d;(5s_-Rgds!DHjpdvEZ1fUeUNU"
    "mY<swgaO1w`CoJ9Zn@cvADAl|5{<o8}1BZO=IzGYoSr)L+N-!|vE&}N&`>PjDliE-_WhaPa`#b>|1Ki{1Gb|yZ1F5loqbiVm"
    "@bG|t{*?bs5B|hh4^mg-Z!)<bM{Nd#I?Iyr_r)O_Be@65ZG7N|``*6vYfz<{p^o%15DH(gcLPLiYP<;Dnh3pRFkm&YFD0^5@"
    "WVUB8DI;2;dS8w$el%LdxWqB7_aN?@9N%D?;%!P$l@^>G7Oila7Pl3;#pyN8FQZ@HzkjzmJ_~g|_fHZ=ZfHe|9PA&&pg+z||"
    "NF;A!O>A9hWNqR)f!mGdT;X?2=C{SX8SjZ>lQ9?k+{JyA4^ZdzG6%s+`fZRbQ6!Jnr-Ep;P{HL*2;V;ON%`rC@+>7yMGVlh0"
    "84=*XbU4UC1TFiSYM;>j?2KaZPW?)ATBejUF6)16FkKjR;x*KGsb~IOg`wXpHs*vvK@i8y4c?D*hd3IL1{n&J8}oV*Is7Bv0"
    "T6?d$VN2qk#`m0?L6^`mGQ-Y<YFmRX=;izY3cWHd){imR$$9B@HCJ9zzB>xP_YYqjWen~B&ff|G$Z##@NTJNk*6xSb;HhgID"
    "qyszAuHoV7>nIAm>d*e7_rT(b~x*iuG<jn6IgKx+goR%)?!)EM+DoeAJCaDjv!o=J+lQj6F4!&HV!HV|t#Zon%8j_bRqjc#5"
    "Uv1d~90EN-Nf<4XARkbXj}6IV0zz4H5N0gXPdJ<-(uKURrycj>id?q6aOM}fby8g96^WZCHWNwq595F59^k&|)?-YkgaqCaG"
    "7J(G8c2CF2_OTThnWqB*xw`FJrO#lzzp*h5B&@ivtLJ~q^dYQ;3i#ufjh#YDFON4CQv_pq)B!D$knDU<$Uwu;{5dF!hVfAnS"
    "u{~@-+zuER!@kF7XeR4#iQ}8iGBBTfRjhP?6ax)JHW{pL!5~c%4r|t1`uV<loXL`TN`!EJ0Vex*A>8n>S`sDs|84UGAZZ3m("
    "^7%R#pbd&&#N!8$MQiQ4zg%ob)k9ed<0;b13CLBc3b8IM2)Xv_(kqr-EtKfIbXgZC3^5yuT<A|8V$)uds#b^%I>+2Qov)0uL"
    "?{O_ShtUBCuN|;bw!VN>dGCP^lXGXJ_qLLLiG~w*xf9z=5MYLRI;!MBzCyUO-%f|-Rirbv461)bS{T5dQH7u2%zxlyXopE%e"
    "RX`i%1zwqJ$C&NQ7SAO`*JK}EZ2r8^>DE0!d^WC~JsIVQjEL}4mYj;zH8&2xSCOXQ(v;SeKy0p1LUy=GYjENtxk%F|;Iq7_3"
    "GgNZ#kYH>7Z_OXY4W(djOqY1*lA9npJIaC$T*4)5#|@hF%A5}y=Srjz9XHJB1Hsx1$_)x>eSO+puR;}FGZ4oOUto+fR3Z6^;"
    "<{L%wG0xv`J`<(&Dn;cBu<jEX(ohip9AG{;qoF+pHbx+t{*ehGTCn&i7lgD;W8{^)~GXc*iG;@&74)t|I>wKZhYZ6q-nTqTX"
    "l%L5h*PPnSvT2ig>=?tx2FEYqNq3(~Pnt^}DOcKAG$E^*N?KGQSuv7xMO8<tQG$c15cNoxP@QQu~EM$In3uxS{OJ@W?oQ>nG"
    "Ih_5*?96R)ncYc1HIW?D<)j2gQ@uNyIL;k}^1^}FvTd-U(Ncmx$)@jka9jIrC+k-TXp2MX{wpgo4OM}3wW+X)>bg|5@h~0se"
    "po}M|ZfVk!M|N4sS3h~Y=Mv+BCC*?>Uy+uicgU{5OqDFwi_WF5=m@E5JxywcaEw&E+kC$C270m;RKegao<6uT=#%$n+)W<yX"
    "(4JpB6Tq3(6_@1meO>_<6-&G^e8gSap<umfJ-Dn$t8ohm3>&JM@5lKmC|OVHq8-(x@H$1Q7(hkXp3v^>w<#B{u_F2?9X<F$j"
    "KkEGSo6$);>qYZG$ffDsg?~PD2SfsJg<h-~8lcxj|(!Qq6E#ib8HH&|}3d5dKw7mWe^MvrR>o(Ym&eOa!EbzTTK}cDCo<J&8"
    "sJqykJ3&Y+6&c)1Rp(uRg5VU;0Yi9Jl|Gc(!!*KZ4UU6nWva~9A{Y?a3b&co*S+K#}xHEyC#^U=xWZ$v#bqK;Sud89&h1(j4"
    "S+GG!CSu)YvTI7K&NX6VES+;!JC#VW$x&_vxVXi<l^oQi!MkK@NhNH@bbVqr^6=q3Js>->SbW7;vRgF?|LsIzABW64#sRf`d"
    ">14MfZIuMtu_9~vsefD-<A<KDqpy9B=)v94!R-#UWI-bn#4)#yKk~EL()2@f&ElP%PMYEydRa65fgo`rI#Z@NpI^M`*zLAB+"
    "3zqp3rgCZ?%tCCp+(6TWrT6+cKKd-7kCEkzs32FDSXf|YMe<l@VkUchJ1xnru4bw>dw}*v>MLYEIst7mppk68Kk7!p|hjxlE"
    "f6JsK%F1v0`c*U^@e*jh%*4<Mc<^e#X56zQ+wRj4lu<A!T%GfpncnQt<4gR9hUthfi2gmf3pu6N_t-`?JDv#dfG|=idAOR8m"
    "GNAE=7!M|Lg7+KQZqC~=jhwo6?V6wE+TPiBV_1uV9f@!{f5D0M!D@VP}VRGgq1f|$RHZBRI67U2Z7t#VveS4BN}lZ=(T;m+S"
    "z*v^VeCKhIpA8wC_aR=LPPdOG%IFCt+`kfy~Bd#VZ>xq@)<l>U%Wm9+XfM2+1>WLP7eaSoIJ(wrf+I+;hpQV`@mhv9btmS)L"
    "RJD2a1b560?`Df7dy&dm!DOwGT+jotZ&0inxFPqrCV73MOsAL9WoV;p9JJ~Ev9<9sz+gSZ04wdnA`KN7nouAU6jt|eaM8VPS"
    "G5=n@TaSb!Yr9c;g>_HGGwbXL9X7R62jCf-DZ8Mdt_JYk;za{$=qxxpg}#l4XBu3odM|3oW4Vm+Gf2r>HR(0q$8NO1w{Eg)a"
    "87KEf`M~-!00UY)csEq<560iMm2<OYqtxtt*qO9V0R$`2Kn^yFCA(WAtGZA%84)>kcAX*8qT|^~a5b0UEMPOJzg*IfL-|SAq"
    ">$mm$n;!7EZQ{vuU>pv{f$k0;xl?sUNEUA8)JcsyuC_d{!<P)mIU0oor*eX+cu#1T?VsHXQ6pp7loX&T__P%{kqDjjepRME2"
    "Ro;G>r8f8Sx1=STD&WvhLeVFc(alXQ&Lu15vVTjSoF}Db2+l|(CrL=a2J#1na^=Z_QIl6<GUff{u-ASN>YW?j5y513YQ;NqS"
    "z7x$hHzr=d2F|QJQ=f{Fb-g@H^buyV>{qTh{QG+ohe`9Irm=q(6+Gx1ECDaVi%EHJ$FA<boL4apw}?zlbk?z)NB^;rEwF<BA"
    "hsXckueLUsE4Rr;ph<V$6}QRV3n&YnSaxtW)2ZUa`c7}E~M@@Ajt_=wh}>Ak+HO%++vo)N33sfN|Ua-+*xmjSxt8wNOmc&(j"
    "{mW`2>=StvwZ^>C`=nlxO$KV`G$OtTMmYb$}p8kO>znvoW&C?DJ~frmL}4E_64RCQo8*RJO$JbPJJowhZw%(`EV@NhsDGl3l"
    ")YccuLFGeO&Z?YQ1$VxNkSVvVWTVkCJ*omU=_PvWSp@C!Bn6ZTqt8?WCx=+*gMI+q7<1uAaMntTh^%Zl<%EgIW(1xskI$u{|"
    "|i(f))@k;H+V+gIg9ZG*4u5bJDaVDf58RSQc>QGcI9STIV7{V4W?d?*cTy?s%8z$;iCCl@<Lrug~DtE|W`7=y23LSo)Q|GWF"
    "xT4z>o^dL^kbs#MRQbS_Hfimtbk*wu0_qc<bSdkdC8iZb!NSxGu>Br~TN2xCECadbejj;xn%UkqHe|0Vwe6%UJO|_}He0MgZ"
    "bzHK19zeg57rYmtg;I;!Cp7l9d0h5$X>j$)Ah|Mg#XxJaUm3PyEU4}MOLPy7WWe13M^()QVYIZhSH1?vET#F3AldDY<!?Qx^"
    "LC|Q`Jc(3Ss{@0vqyX>%6CGyFmYWxDIz1D2Hnt$8nW=lv<#}2&0bq#V!sFok#I1IqEdbNt~vb(H)I(J-Ez?#ZI3v0sLVbQwa"
    ")Lr6OQWinm0SM-8`xwUR=9d$DZ|`W^Y`F;$q~<<e@jmq(tG<qO)z7{~j7b}}?18`(tz<%<%Fx_m3AXsDRI0wbT={OYj&f<qF"
    "WRt3wj`?6QZF~12efjLTV+HqVG4Rn3dll`h$`rzhF1$8>4H8?JrCsoM`m`%~ja0U`(ZEnum;rl9bbH>{0AkuP1(oCr<hZ1Is"
    "ipjyW-;$gkBvB*G-K5{dRVg@6LZ^VfxgX%1Z=~IT@%p{V>J#S)mRGMr3oP4!Lrfu#23_h+6x?`Ul|Lln$F_#vAJ{&3;9*$k%"
    "*)Ws?%}$5=*~-1fENVcV#M>8To4X#fdJ&F3###Lf&Q)03ok@Rb*mPlQj0##0&3<@wo(Xh#V85&OUm__-g_+N4~)Rq4rBN?fx"
    "F*9TX`Gu-CVoux>I@LPGs+e%AN}}x}QpTLYFAtu@}>Er-=kFZiO;o1Guzr%b(tJl^0Lkz&!7|<uB$adzK@Ezp6Kpj=&h}720"
    "6$C>5=8j)M;E9%Ng`l1q>+9S;91mCSL!(^|xZ>Qj1-BJM+vq7l<8^g_2G+q$i*kpB-e&1(k"
)
_POSTGRESQL_DDL = (
    "c-rk<OLN>d5<bVjf=9bbu5!F_Dpy6GB-(YPtgP%NdqH7H%!m<R21&`2U%vn!ARY}6BuCQdag&CaZUXqe?na}5Ik{LJU#^17;"
    "~zh*f-=0y^P~)3zxpP_DGB~_d~x#2@x|+J-@khkoSk0=XTN{?bQHY$rixSYcb*L`zW+{b5J%$CKfYHVg_PimL<m>G<>{}h&z"
    "Hx){uccA^zxVH-{61eXDg+BT||@G|8{Zu>+!{(!M|322Cw7j&8s)B-o6dWiU~<cRt4+4&LT{A!P~d5PUPO_b+yjFqLh>+-jZ"
    "e%s=SCp(UTvvQNY_RC0iyJIl5cmU6SJ{_~+;IGvxt)qq-E|d#{ZkuGsq)RT-R~U9Ns!U8q9qbrP3X?ok<;hjy~j0nHTu?5Fd"
    "K)#=Y?{Il2M4c`P8tDjaEtFx2U=K-Yrb2g?QSD#jF4o{9hpB#T&dCd0d*~ir%LHreI6ONSmWReX)$PE_g8AcvbGW2?Zh8A0("
    "_~y|9*)1m^(ajTIw$VIKO-rLwjJHD7t{7T;r?m)ify21kfjp@*e1qczuM>jGBxh_gXo!;}zb(-%POjr@8~k{F{%Li5=4;Fzo"
    "<x+~#ATdkVE-Y8{eE`(@84Gv&W-{;1^3Rr1^_A-I!sJpK<BsW^<N~c8aRb{WCzQ1tUZhQ=VNy7^WRUJ3V~rNC!?SuIJ_dXK>"
    ">4}NxmZlW%)cXbnk(jaJnVrI@uwo3EEN|aeo1r9v|xzR`Csao>obk!+Qs3k0lkH1Hxv2leX>-hYSyC9HJe;beNy_+6*#rCHs"
    "ywJY*^<;|?3)k6elTh-4A`pm}}f<WPinFIZEsrp(Gw&=3Cu;EtvS=;$n`h@&*lP?+Gd>=rXjkZYct_OLNyRx~zRRNtv1`ikJ"
    "Fr<L{={P8CK%BH+=!REuVsw37{W{hjrV`!S6JV3k2v&3rMQw5YAZa_%t-`6HblhYeLRn+Iz&<R<VGLwp=F1+&-bJt8$=z&^z"
    "Gl3dwn$KrTRd}pPp0mtTrT2U`W%qFKv=jxQaUOZuh?0D%Nfr_i%8CKeW2MevG0q4R^Tu>r_QxgJHodUsOWJi@m}eyk>u2W4g"
    "mviWXYUr`uIboeP^F9j<{Yy05+#}lc@qgD0;l`&rv2K(A>HmsEiN?0Y{eD-4HLIp$0VdI8GYa;ZGMCq%DgTB`7aK58NI}mtN"
    "aqHVO7cn>+{9w$)))kdvW0h@4R(F0?Raou5;{%p+hnxrUq||VwZ1F3{<4I^0i@g*`-GKA5P;G#buG;9dd6073_U(a~h#5TwV"
    ">P?865=sg~Gdf;Kl&hB;d|7|T(+iF?iq)qeKg+!6Kfnz;=ORl0V_oWs#pnuL@=oHQPu3{jZn<>UQx&ELM86ajP&IS<2{QXbF"
    "2PC2S6u55sk)&y|+@%gxHFu#515wQwKl`=Y1=Ws`pFL^gz`ow4%$EcwBO&l@yu|GC((nicoW@Jqdxt&exBE(}2i}`KFRB_$|"
    "&SH&Af@+$G&p&*tsZJR>lG3A%^aAhnwQERsMT74mM%QE)T(17ORO#40K+Kz0)}9P<ct(cXF+)yCs)|hxz-PV<v5u3tiV4K_5"
    "=CT#>!bo5C&~CWL<By|@`?a&(wl(w&T1uk);pR!Eh{7&2nCjkk?35Mmzfzx*&;&!!Z7BZU%2y38(<HR%2}Sm0<DHRh6{D7={"
    "Qi|tgM_QiNmGg;LbzGQP9}6qhMk$J2P8HafOn6+ifdVxh+;^__f9QOapsYHFK}ma&>J?*%ig1v-W9CHaTrW`{rFXd`GMQZz^"
    "{e8HzEk_QQ85lo4}_x(VcHk|w<Ube_a+;B}F5J%E^+c^XurK|1Ei6@b&k_MiJwC(LWgq5?|3)G=+^`X#?T@^YANN#))N>)K4"
    "t?wQ3ZCM7*GdCo<{Seh@%!)pc%OSQt&_2rK<zh@J(IKO8kp=3$=^5HNN4*=)Ib~6(UnuLCwmT6I}A*g4LS%fqVmc^z?v{<T1"
    "Nx8tPCL~}+bkWqUi0)yQpzJHCZf*jWMS*F-R#I8GV-mxhM%KVhUELO>GuXBuPL|Bqp4MeF?+7U?HD#-Zdz6%{+svOjgF?{?s"
    "@8B8wm-U(^po>5W=4;h+X(6}NFHo4HO;VtWkv1evJk&-dK75Wb?C7ufLkO$%Or!i7JXQzM@E@VmDFaTHpNhbx+WK4#Y_gR&>"
    "C0F7J3Dl-8a-a<R8pzl$Bq6m8oRYj6Io>%?;iXRN(5$p7P>yP<e&lfB4>N1vIMbk#35Mf)~{rfg;Usf$*`c)07XQnc2$IG_I"
    "=g<1QX4sh1daZ<(e$w>%1YkPJvpP>ovB<M}#N6QF6B6Q*hMrC3InJ~7MQef>74*JXi2KjQ*<cBAyz)358_YdQk&G}(zg&R1{"
    "lzYzPe5qrQc$U7O@3#cb+QGy9T%bY;M)FKYwK`N#mzcb~VHbho1(TvbK@iQH~p?gWd=7^*i-7r+ykZvjUxWY8bNLgC<#coNw"
    "y{b?`Zb$+jh{cqJJQWADA)RbCq^TG|8=9xhu?Y3!Djz;{Y=gb*cO96SI=G##hD>N+3O~}=@=JU+S(<u4vYx$5)k>3WM<;8dz"
    "2GE|cxQ?PXVVK|Ej#-LXS>}pYjI7ptKV4~AXF*XqL5HV?KWQx?|4rz3oq-6rxbpu7}n08YWSW*HBG+6IbHfx^0nun8rt<|qU"
    "IiORm;O12R;(g?m(JReL=z)C#b^P=U81fOn{leQ^r<7v363&Z@=cw3DMySX`tYU6_C?9HAA{eG$D9$QmrYJV8h2}P?R(~_fz"
    "w0lDV_qVM#ZrX=ks4_*%r2lv6;KUqA6HT9#Hf-AB2xfQngmETL!u3Oi$9Q6hoO)G|Dr-3h5?N)tY{fGFmt<@zA%uYBzl&glh"
    "BUTw<^7v)u6joyM}B%_#faUDXS`Ihp9BV@;$qkzmnciVTCMIFvUlAvy9%+iRdNsDS^Wjng~jkBVzT6n-OoY&Pz3%34c9daJR"
    "<hcMg;>=FRsU8-y9>!_I|1d8r{hAYI*lX6!22185n$moz-4Y20Aoli(l|45spH>i|ZX~MolZFJ^NE`-reE)E1ybds24Pn5lM"
    "!!f#296>W$YlA|jU3$SLY-H+*bcC_i;M0InMmTFMX5Aoi!?#5z@ieu)FRz_Ew6oK7wQqoTu{l>Y%ZWdKE@BIm|ooi=un)3MU"
    "mWQxi;Y)9NL5-n6~8=Ge6bltotn|N0sC)%Ib7YC}^ZNF-anMh1`@lHc4h%CR#c2rLPdWtMJUD5|28@??)N3*JAhbAfkN*AV{"
    "EN*eL0tBf2zKHnd;W3!i>{U7r=|!{i3sJVoR#5_Sjb3<U0Yw8=@22dvIzv-Nh<M~(Py=yjATsXH&gyF;-D%X<o(A!&-`^rQs"
    "Dp~W&yJ)A9S`XOJW1J2}1TISs;D9+!blyF~CUd8?SVCAU`^IfvgRrvMT7&BZxqm9Cl8wGb0wAN-NyK>)wpJN&HDbx`;#)EKA"
    "b}+f_uTVj^{3Z)k?|{oO#lsNqMYGABkryz5Gbzv2rGiA=H48&sgc>c&7AqR}{^rQR;ViG>(Cvje4_X6Ez)KrLQrz1yx`!{nm"
    "L`+Uph%UpvuPNc?qe-`VJt?xtiz!l5j0SZI!KEZmkRlAEEZ`1R^6(S>9<rW)4^j_hISu<`qW8#BxT`BWWuS<GpxpwTTC<f`2"
    "7t|;;20hV6At=w2C(jNM`A^)Fo(D`wWty&3sFfs#5zXke=Ns&$U^Yu<CuVt1LkdAstReCT3up-si=-byH-joN0~>O^!t1plp"
    "s=Y8O6@_w}(y<Hs&i62(|GSY|oY{*GqEe-pIcRhFxRM)uv<C{{S;Tc#u{W9xNW<SRdV&Fw_R{)DYs*T!iVA9c21pT_4NOofb"
    "V{Y-@c`+0{dbS;WCP!-HE1Bz^&|El;o#OJTnY_$5&zTJ^^*G0RwYoBHU?U7Mpm~j=VG7@}&suzct;sqXTN~CLi=XOJ9g{)+L"
    "e!8y_8B0y~88>%EY(nA34^!$sHUyXPI)Ob_8S)!xz;Y3vN)V>BPAW&`v05kLQLpi=ON;lGXqONN3zIY2=6f7&iE_Kq4&=_ee"
    "f9Zib8{PAlf9_)xs@*20YJVqXR|ek?Rj0e=gz!l;W}dbRl;G)*=@H47BlE^D1yJS)ih2yxbUUM{4z3RH+yjw=4p|Tir;gAOR"
    ")G$N^Q7uDN-{^_<|BR*Wvrag+oKtFut6|SX$ksqZYQ80}&wWx6IngbL(ku57$8V17$I#!#FN7r$P&Km}Jl~y;#Vip|wCxB}c"
    "7>DT&?$(|8kyxav*p$l|I?-~jfsiP1QPj8Yr0rpH+V%%Y52LK{gwzsuUR2JMn~^pq?9_qnti=GP%l%2Il5(+u--Ksz-G^0n-"
    "!#)?^qQB}T?6V+5qUICJ?O@6pv|G^=TO2eF{*nZKm<=E#4_rM&hGi^F7$$EM}>)>IL*FQKPETK|`yaLxbepi+(fn66Z4W}oO"
    "mgW|X9nP2BqKw}IN-JtfKj|C*l<=EX{12ur=j1FQi3*|ilRo5E`QR+_bs=4IHvt$QNwWdvw2PzFJk}FQ@80<qyfy&~cR`j0Z"
    "R(I0Fgah9JtX{x^7`ICvN{0I!_&|iroNdu0?Yi^-b;Ic7X;s8!23fkQ2Vz)0J7u--te|S|CZ>57si9SMGIr0MRn7Fn(5A32w"
    "|;gOnmK@bX~0TURUwsKJYc&82&x+_BRX{-X6Z6YszhRkdNFU?!189abZjQGbGRG((yf8ITe?RNbsU#D0A0?Px-d^SxsBH_sE"
    "Uq)2=6fFhkl|0i^L;wl>00Xk)!V8*Dv=qD98D*P+}SZt9qGX}F=oVxNVQDdu@x3;%(FF+E2Cv$03PfawK#q1(ev-Nx17{|8o"
    "~$bb"
)

TABLES = ['schools', 'outbox_messages', 'rooms', 'subjects', 'teachers', 'terms', 'admin_classes', 'periods', 'teaching_classes', 'users', 'walking_groups', 'ai_provider_profiles', 'audit_logs', 'course_requirements', 'idempotency_records', 'import_batches', 'import_workspaces', 'rules', 'schedule_plans', 'students', 'user_sessions', 'ai_conversion_jobs', 'import_issues', 'schedule_snapshots', 'teaching_class_memberships', 'ai_consent_records', 'ai_conversion_datasets', 'ai_input_assets', 'ai_job_events', 'schedule_jobs', 'schedule_versions', 'ai_clarifications', 'export_jobs', 'job_events', 'schedule_commands', 'schedule_entries']
RLS_TABLES = ['outbox_messages', 'rooms', 'subjects', 'teachers', 'terms', 'admin_classes', 'periods', 'teaching_classes', 'walking_groups', 'ai_provider_profiles', 'audit_logs', 'course_requirements', 'idempotency_records', 'import_batches', 'import_workspaces', 'rules', 'schedule_plans', 'students', 'ai_conversion_jobs', 'import_issues', 'schedule_snapshots', 'teaching_class_memberships', 'ai_consent_records', 'ai_conversion_datasets', 'ai_input_assets', 'ai_job_events', 'schedule_jobs', 'schedule_versions', 'ai_clarifications', 'export_jobs', 'job_events', 'schedule_commands', 'schedule_entries']


def _statements(payload: str) -> list[str]:
    schema = zlib.decompress(base64.b85decode(payload)).decode("utf-8")
    return [statement for statement in schema.split(_STATEMENT_BOUNDARY) if statement.strip()]


def upgrade() -> None:
    bind = op.get_bind()
    payload = _POSTGRESQL_DDL if bind.dialect.name == "postgresql" else _SQLITE_DDL
    for statement in _statements(payload):
        op.execute(statement)
    if bind.dialect.name != "postgresql":
        return
    for table_name in RLS_TABLES:
        op.execute(f'ALTER TABLE "{table_name}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{table_name}" FORCE ROW LEVEL SECURITY')
        op.execute(
            f'CREATE POLICY "{table_name}_school_isolation" ON "{table_name}" '
            "USING (school_id::text = current_setting('app.school_id', true)) "
            "WITH CHECK (school_id::text = current_setting('app.school_id', true))"
        )


def downgrade() -> None:
    for table_name in reversed(TABLES):
        op.execute(f'DROP TABLE IF EXISTS "{table_name}"')
