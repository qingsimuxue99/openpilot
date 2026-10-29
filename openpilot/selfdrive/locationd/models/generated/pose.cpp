#include "pose.h"

namespace {
#define DIM 18
#define EDIM 18
#define MEDIM 18
typedef void (*Hfun)(double *, double *, double *);
const static double MAHA_THRESH_4 = 7.814727903251177;
const static double MAHA_THRESH_10 = 7.814727903251177;
const static double MAHA_THRESH_13 = 7.814727903251177;
const static double MAHA_THRESH_14 = 7.814727903251177;

/******************************************************************************
 *                      Code generated with SymPy 1.14.0                      *
 *                                                                            *
 *              See http://www.sympy.org/ for more information.               *
 *                                                                            *
 *                         This file is part of 'ekf'                         *
 ******************************************************************************/
void err_fun(double *nom_x, double *delta_x, double *out_6490590167745645803) {
   out_6490590167745645803[0] = delta_x[0] + nom_x[0];
   out_6490590167745645803[1] = delta_x[1] + nom_x[1];
   out_6490590167745645803[2] = delta_x[2] + nom_x[2];
   out_6490590167745645803[3] = delta_x[3] + nom_x[3];
   out_6490590167745645803[4] = delta_x[4] + nom_x[4];
   out_6490590167745645803[5] = delta_x[5] + nom_x[5];
   out_6490590167745645803[6] = delta_x[6] + nom_x[6];
   out_6490590167745645803[7] = delta_x[7] + nom_x[7];
   out_6490590167745645803[8] = delta_x[8] + nom_x[8];
   out_6490590167745645803[9] = delta_x[9] + nom_x[9];
   out_6490590167745645803[10] = delta_x[10] + nom_x[10];
   out_6490590167745645803[11] = delta_x[11] + nom_x[11];
   out_6490590167745645803[12] = delta_x[12] + nom_x[12];
   out_6490590167745645803[13] = delta_x[13] + nom_x[13];
   out_6490590167745645803[14] = delta_x[14] + nom_x[14];
   out_6490590167745645803[15] = delta_x[15] + nom_x[15];
   out_6490590167745645803[16] = delta_x[16] + nom_x[16];
   out_6490590167745645803[17] = delta_x[17] + nom_x[17];
}
void inv_err_fun(double *nom_x, double *true_x, double *out_8208015593658286891) {
   out_8208015593658286891[0] = -nom_x[0] + true_x[0];
   out_8208015593658286891[1] = -nom_x[1] + true_x[1];
   out_8208015593658286891[2] = -nom_x[2] + true_x[2];
   out_8208015593658286891[3] = -nom_x[3] + true_x[3];
   out_8208015593658286891[4] = -nom_x[4] + true_x[4];
   out_8208015593658286891[5] = -nom_x[5] + true_x[5];
   out_8208015593658286891[6] = -nom_x[6] + true_x[6];
   out_8208015593658286891[7] = -nom_x[7] + true_x[7];
   out_8208015593658286891[8] = -nom_x[8] + true_x[8];
   out_8208015593658286891[9] = -nom_x[9] + true_x[9];
   out_8208015593658286891[10] = -nom_x[10] + true_x[10];
   out_8208015593658286891[11] = -nom_x[11] + true_x[11];
   out_8208015593658286891[12] = -nom_x[12] + true_x[12];
   out_8208015593658286891[13] = -nom_x[13] + true_x[13];
   out_8208015593658286891[14] = -nom_x[14] + true_x[14];
   out_8208015593658286891[15] = -nom_x[15] + true_x[15];
   out_8208015593658286891[16] = -nom_x[16] + true_x[16];
   out_8208015593658286891[17] = -nom_x[17] + true_x[17];
}
void H_mod_fun(double *state, double *out_3329024994647892568) {
   out_3329024994647892568[0] = 1.0;
   out_3329024994647892568[1] = 0.0;
   out_3329024994647892568[2] = 0.0;
   out_3329024994647892568[3] = 0.0;
   out_3329024994647892568[4] = 0.0;
   out_3329024994647892568[5] = 0.0;
   out_3329024994647892568[6] = 0.0;
   out_3329024994647892568[7] = 0.0;
   out_3329024994647892568[8] = 0.0;
   out_3329024994647892568[9] = 0.0;
   out_3329024994647892568[10] = 0.0;
   out_3329024994647892568[11] = 0.0;
   out_3329024994647892568[12] = 0.0;
   out_3329024994647892568[13] = 0.0;
   out_3329024994647892568[14] = 0.0;
   out_3329024994647892568[15] = 0.0;
   out_3329024994647892568[16] = 0.0;
   out_3329024994647892568[17] = 0.0;
   out_3329024994647892568[18] = 0.0;
   out_3329024994647892568[19] = 1.0;
   out_3329024994647892568[20] = 0.0;
   out_3329024994647892568[21] = 0.0;
   out_3329024994647892568[22] = 0.0;
   out_3329024994647892568[23] = 0.0;
   out_3329024994647892568[24] = 0.0;
   out_3329024994647892568[25] = 0.0;
   out_3329024994647892568[26] = 0.0;
   out_3329024994647892568[27] = 0.0;
   out_3329024994647892568[28] = 0.0;
   out_3329024994647892568[29] = 0.0;
   out_3329024994647892568[30] = 0.0;
   out_3329024994647892568[31] = 0.0;
   out_3329024994647892568[32] = 0.0;
   out_3329024994647892568[33] = 0.0;
   out_3329024994647892568[34] = 0.0;
   out_3329024994647892568[35] = 0.0;
   out_3329024994647892568[36] = 0.0;
   out_3329024994647892568[37] = 0.0;
   out_3329024994647892568[38] = 1.0;
   out_3329024994647892568[39] = 0.0;
   out_3329024994647892568[40] = 0.0;
   out_3329024994647892568[41] = 0.0;
   out_3329024994647892568[42] = 0.0;
   out_3329024994647892568[43] = 0.0;
   out_3329024994647892568[44] = 0.0;
   out_3329024994647892568[45] = 0.0;
   out_3329024994647892568[46] = 0.0;
   out_3329024994647892568[47] = 0.0;
   out_3329024994647892568[48] = 0.0;
   out_3329024994647892568[49] = 0.0;
   out_3329024994647892568[50] = 0.0;
   out_3329024994647892568[51] = 0.0;
   out_3329024994647892568[52] = 0.0;
   out_3329024994647892568[53] = 0.0;
   out_3329024994647892568[54] = 0.0;
   out_3329024994647892568[55] = 0.0;
   out_3329024994647892568[56] = 0.0;
   out_3329024994647892568[57] = 1.0;
   out_3329024994647892568[58] = 0.0;
   out_3329024994647892568[59] = 0.0;
   out_3329024994647892568[60] = 0.0;
   out_3329024994647892568[61] = 0.0;
   out_3329024994647892568[62] = 0.0;
   out_3329024994647892568[63] = 0.0;
   out_3329024994647892568[64] = 0.0;
   out_3329024994647892568[65] = 0.0;
   out_3329024994647892568[66] = 0.0;
   out_3329024994647892568[67] = 0.0;
   out_3329024994647892568[68] = 0.0;
   out_3329024994647892568[69] = 0.0;
   out_3329024994647892568[70] = 0.0;
   out_3329024994647892568[71] = 0.0;
   out_3329024994647892568[72] = 0.0;
   out_3329024994647892568[73] = 0.0;
   out_3329024994647892568[74] = 0.0;
   out_3329024994647892568[75] = 0.0;
   out_3329024994647892568[76] = 1.0;
   out_3329024994647892568[77] = 0.0;
   out_3329024994647892568[78] = 0.0;
   out_3329024994647892568[79] = 0.0;
   out_3329024994647892568[80] = 0.0;
   out_3329024994647892568[81] = 0.0;
   out_3329024994647892568[82] = 0.0;
   out_3329024994647892568[83] = 0.0;
   out_3329024994647892568[84] = 0.0;
   out_3329024994647892568[85] = 0.0;
   out_3329024994647892568[86] = 0.0;
   out_3329024994647892568[87] = 0.0;
   out_3329024994647892568[88] = 0.0;
   out_3329024994647892568[89] = 0.0;
   out_3329024994647892568[90] = 0.0;
   out_3329024994647892568[91] = 0.0;
   out_3329024994647892568[92] = 0.0;
   out_3329024994647892568[93] = 0.0;
   out_3329024994647892568[94] = 0.0;
   out_3329024994647892568[95] = 1.0;
   out_3329024994647892568[96] = 0.0;
   out_3329024994647892568[97] = 0.0;
   out_3329024994647892568[98] = 0.0;
   out_3329024994647892568[99] = 0.0;
   out_3329024994647892568[100] = 0.0;
   out_3329024994647892568[101] = 0.0;
   out_3329024994647892568[102] = 0.0;
   out_3329024994647892568[103] = 0.0;
   out_3329024994647892568[104] = 0.0;
   out_3329024994647892568[105] = 0.0;
   out_3329024994647892568[106] = 0.0;
   out_3329024994647892568[107] = 0.0;
   out_3329024994647892568[108] = 0.0;
   out_3329024994647892568[109] = 0.0;
   out_3329024994647892568[110] = 0.0;
   out_3329024994647892568[111] = 0.0;
   out_3329024994647892568[112] = 0.0;
   out_3329024994647892568[113] = 0.0;
   out_3329024994647892568[114] = 1.0;
   out_3329024994647892568[115] = 0.0;
   out_3329024994647892568[116] = 0.0;
   out_3329024994647892568[117] = 0.0;
   out_3329024994647892568[118] = 0.0;
   out_3329024994647892568[119] = 0.0;
   out_3329024994647892568[120] = 0.0;
   out_3329024994647892568[121] = 0.0;
   out_3329024994647892568[122] = 0.0;
   out_3329024994647892568[123] = 0.0;
   out_3329024994647892568[124] = 0.0;
   out_3329024994647892568[125] = 0.0;
   out_3329024994647892568[126] = 0.0;
   out_3329024994647892568[127] = 0.0;
   out_3329024994647892568[128] = 0.0;
   out_3329024994647892568[129] = 0.0;
   out_3329024994647892568[130] = 0.0;
   out_3329024994647892568[131] = 0.0;
   out_3329024994647892568[132] = 0.0;
   out_3329024994647892568[133] = 1.0;
   out_3329024994647892568[134] = 0.0;
   out_3329024994647892568[135] = 0.0;
   out_3329024994647892568[136] = 0.0;
   out_3329024994647892568[137] = 0.0;
   out_3329024994647892568[138] = 0.0;
   out_3329024994647892568[139] = 0.0;
   out_3329024994647892568[140] = 0.0;
   out_3329024994647892568[141] = 0.0;
   out_3329024994647892568[142] = 0.0;
   out_3329024994647892568[143] = 0.0;
   out_3329024994647892568[144] = 0.0;
   out_3329024994647892568[145] = 0.0;
   out_3329024994647892568[146] = 0.0;
   out_3329024994647892568[147] = 0.0;
   out_3329024994647892568[148] = 0.0;
   out_3329024994647892568[149] = 0.0;
   out_3329024994647892568[150] = 0.0;
   out_3329024994647892568[151] = 0.0;
   out_3329024994647892568[152] = 1.0;
   out_3329024994647892568[153] = 0.0;
   out_3329024994647892568[154] = 0.0;
   out_3329024994647892568[155] = 0.0;
   out_3329024994647892568[156] = 0.0;
   out_3329024994647892568[157] = 0.0;
   out_3329024994647892568[158] = 0.0;
   out_3329024994647892568[159] = 0.0;
   out_3329024994647892568[160] = 0.0;
   out_3329024994647892568[161] = 0.0;
   out_3329024994647892568[162] = 0.0;
   out_3329024994647892568[163] = 0.0;
   out_3329024994647892568[164] = 0.0;
   out_3329024994647892568[165] = 0.0;
   out_3329024994647892568[166] = 0.0;
   out_3329024994647892568[167] = 0.0;
   out_3329024994647892568[168] = 0.0;
   out_3329024994647892568[169] = 0.0;
   out_3329024994647892568[170] = 0.0;
   out_3329024994647892568[171] = 1.0;
   out_3329024994647892568[172] = 0.0;
   out_3329024994647892568[173] = 0.0;
   out_3329024994647892568[174] = 0.0;
   out_3329024994647892568[175] = 0.0;
   out_3329024994647892568[176] = 0.0;
   out_3329024994647892568[177] = 0.0;
   out_3329024994647892568[178] = 0.0;
   out_3329024994647892568[179] = 0.0;
   out_3329024994647892568[180] = 0.0;
   out_3329024994647892568[181] = 0.0;
   out_3329024994647892568[182] = 0.0;
   out_3329024994647892568[183] = 0.0;
   out_3329024994647892568[184] = 0.0;
   out_3329024994647892568[185] = 0.0;
   out_3329024994647892568[186] = 0.0;
   out_3329024994647892568[187] = 0.0;
   out_3329024994647892568[188] = 0.0;
   out_3329024994647892568[189] = 0.0;
   out_3329024994647892568[190] = 1.0;
   out_3329024994647892568[191] = 0.0;
   out_3329024994647892568[192] = 0.0;
   out_3329024994647892568[193] = 0.0;
   out_3329024994647892568[194] = 0.0;
   out_3329024994647892568[195] = 0.0;
   out_3329024994647892568[196] = 0.0;
   out_3329024994647892568[197] = 0.0;
   out_3329024994647892568[198] = 0.0;
   out_3329024994647892568[199] = 0.0;
   out_3329024994647892568[200] = 0.0;
   out_3329024994647892568[201] = 0.0;
   out_3329024994647892568[202] = 0.0;
   out_3329024994647892568[203] = 0.0;
   out_3329024994647892568[204] = 0.0;
   out_3329024994647892568[205] = 0.0;
   out_3329024994647892568[206] = 0.0;
   out_3329024994647892568[207] = 0.0;
   out_3329024994647892568[208] = 0.0;
   out_3329024994647892568[209] = 1.0;
   out_3329024994647892568[210] = 0.0;
   out_3329024994647892568[211] = 0.0;
   out_3329024994647892568[212] = 0.0;
   out_3329024994647892568[213] = 0.0;
   out_3329024994647892568[214] = 0.0;
   out_3329024994647892568[215] = 0.0;
   out_3329024994647892568[216] = 0.0;
   out_3329024994647892568[217] = 0.0;
   out_3329024994647892568[218] = 0.0;
   out_3329024994647892568[219] = 0.0;
   out_3329024994647892568[220] = 0.0;
   out_3329024994647892568[221] = 0.0;
   out_3329024994647892568[222] = 0.0;
   out_3329024994647892568[223] = 0.0;
   out_3329024994647892568[224] = 0.0;
   out_3329024994647892568[225] = 0.0;
   out_3329024994647892568[226] = 0.0;
   out_3329024994647892568[227] = 0.0;
   out_3329024994647892568[228] = 1.0;
   out_3329024994647892568[229] = 0.0;
   out_3329024994647892568[230] = 0.0;
   out_3329024994647892568[231] = 0.0;
   out_3329024994647892568[232] = 0.0;
   out_3329024994647892568[233] = 0.0;
   out_3329024994647892568[234] = 0.0;
   out_3329024994647892568[235] = 0.0;
   out_3329024994647892568[236] = 0.0;
   out_3329024994647892568[237] = 0.0;
   out_3329024994647892568[238] = 0.0;
   out_3329024994647892568[239] = 0.0;
   out_3329024994647892568[240] = 0.0;
   out_3329024994647892568[241] = 0.0;
   out_3329024994647892568[242] = 0.0;
   out_3329024994647892568[243] = 0.0;
   out_3329024994647892568[244] = 0.0;
   out_3329024994647892568[245] = 0.0;
   out_3329024994647892568[246] = 0.0;
   out_3329024994647892568[247] = 1.0;
   out_3329024994647892568[248] = 0.0;
   out_3329024994647892568[249] = 0.0;
   out_3329024994647892568[250] = 0.0;
   out_3329024994647892568[251] = 0.0;
   out_3329024994647892568[252] = 0.0;
   out_3329024994647892568[253] = 0.0;
   out_3329024994647892568[254] = 0.0;
   out_3329024994647892568[255] = 0.0;
   out_3329024994647892568[256] = 0.0;
   out_3329024994647892568[257] = 0.0;
   out_3329024994647892568[258] = 0.0;
   out_3329024994647892568[259] = 0.0;
   out_3329024994647892568[260] = 0.0;
   out_3329024994647892568[261] = 0.0;
   out_3329024994647892568[262] = 0.0;
   out_3329024994647892568[263] = 0.0;
   out_3329024994647892568[264] = 0.0;
   out_3329024994647892568[265] = 0.0;
   out_3329024994647892568[266] = 1.0;
   out_3329024994647892568[267] = 0.0;
   out_3329024994647892568[268] = 0.0;
   out_3329024994647892568[269] = 0.0;
   out_3329024994647892568[270] = 0.0;
   out_3329024994647892568[271] = 0.0;
   out_3329024994647892568[272] = 0.0;
   out_3329024994647892568[273] = 0.0;
   out_3329024994647892568[274] = 0.0;
   out_3329024994647892568[275] = 0.0;
   out_3329024994647892568[276] = 0.0;
   out_3329024994647892568[277] = 0.0;
   out_3329024994647892568[278] = 0.0;
   out_3329024994647892568[279] = 0.0;
   out_3329024994647892568[280] = 0.0;
   out_3329024994647892568[281] = 0.0;
   out_3329024994647892568[282] = 0.0;
   out_3329024994647892568[283] = 0.0;
   out_3329024994647892568[284] = 0.0;
   out_3329024994647892568[285] = 1.0;
   out_3329024994647892568[286] = 0.0;
   out_3329024994647892568[287] = 0.0;
   out_3329024994647892568[288] = 0.0;
   out_3329024994647892568[289] = 0.0;
   out_3329024994647892568[290] = 0.0;
   out_3329024994647892568[291] = 0.0;
   out_3329024994647892568[292] = 0.0;
   out_3329024994647892568[293] = 0.0;
   out_3329024994647892568[294] = 0.0;
   out_3329024994647892568[295] = 0.0;
   out_3329024994647892568[296] = 0.0;
   out_3329024994647892568[297] = 0.0;
   out_3329024994647892568[298] = 0.0;
   out_3329024994647892568[299] = 0.0;
   out_3329024994647892568[300] = 0.0;
   out_3329024994647892568[301] = 0.0;
   out_3329024994647892568[302] = 0.0;
   out_3329024994647892568[303] = 0.0;
   out_3329024994647892568[304] = 1.0;
   out_3329024994647892568[305] = 0.0;
   out_3329024994647892568[306] = 0.0;
   out_3329024994647892568[307] = 0.0;
   out_3329024994647892568[308] = 0.0;
   out_3329024994647892568[309] = 0.0;
   out_3329024994647892568[310] = 0.0;
   out_3329024994647892568[311] = 0.0;
   out_3329024994647892568[312] = 0.0;
   out_3329024994647892568[313] = 0.0;
   out_3329024994647892568[314] = 0.0;
   out_3329024994647892568[315] = 0.0;
   out_3329024994647892568[316] = 0.0;
   out_3329024994647892568[317] = 0.0;
   out_3329024994647892568[318] = 0.0;
   out_3329024994647892568[319] = 0.0;
   out_3329024994647892568[320] = 0.0;
   out_3329024994647892568[321] = 0.0;
   out_3329024994647892568[322] = 0.0;
   out_3329024994647892568[323] = 1.0;
}
void f_fun(double *state, double dt, double *out_308354292109083316) {
   out_308354292109083316[0] = atan2((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) - (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) + sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), -(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]));
   out_308354292109083316[1] = asin(sin(dt*state[7])*cos(state[0])*cos(state[1]) - sin(dt*state[8])*sin(state[0])*cos(dt*state[7])*cos(state[1]) + sin(state[1])*cos(dt*state[7])*cos(dt*state[8]));
   out_308354292109083316[2] = atan2(-(-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]), -(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]));
   out_308354292109083316[3] = dt*state[12] + state[3];
   out_308354292109083316[4] = dt*state[13] + state[4];
   out_308354292109083316[5] = dt*state[14] + state[5];
   out_308354292109083316[6] = state[6];
   out_308354292109083316[7] = state[7];
   out_308354292109083316[8] = state[8];
   out_308354292109083316[9] = state[9];
   out_308354292109083316[10] = state[10];
   out_308354292109083316[11] = state[11];
   out_308354292109083316[12] = state[12];
   out_308354292109083316[13] = state[13];
   out_308354292109083316[14] = state[14];
   out_308354292109083316[15] = state[15];
   out_308354292109083316[16] = state[16];
   out_308354292109083316[17] = state[17];
}
void F_fun(double *state, double dt, double *out_4659436785194574136) {
   out_4659436785194574136[0] = ((-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*cos(state[0])*cos(state[1]) - sin(state[0])*cos(dt*state[6])*cos(dt*state[7])*cos(state[1]))*(-(sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) + (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) - sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]))/(pow(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2) + pow((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) - (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) + sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2)) + ((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*cos(state[0])*cos(state[1]) - sin(dt*state[6])*sin(state[0])*cos(dt*state[7])*cos(state[1]))*(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]))/(pow(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2) + pow((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) - (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) + sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2));
   out_4659436785194574136[1] = ((-sin(dt*state[6])*sin(dt*state[8]) - sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*cos(state[1]) - (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*sin(state[1]) - sin(state[1])*cos(dt*state[6])*cos(dt*state[7])*cos(state[0]))*(-(sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) + (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) - sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]))/(pow(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2) + pow((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) - (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) + sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2)) + (-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]))*(-(sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*sin(state[1]) + (-sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) + sin(dt*state[8])*cos(dt*state[6]))*cos(state[1]) - sin(dt*state[6])*sin(state[1])*cos(dt*state[7])*cos(state[0]))/(pow(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2) + pow((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) - (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) + sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2));
   out_4659436785194574136[2] = 0;
   out_4659436785194574136[3] = 0;
   out_4659436785194574136[4] = 0;
   out_4659436785194574136[5] = 0;
   out_4659436785194574136[6] = (-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]))*(dt*cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]) + (-dt*sin(dt*state[6])*sin(dt*state[8]) - dt*sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-dt*sin(dt*state[6])*cos(dt*state[8]) + dt*sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]))/(pow(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2) + pow((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) - (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) + sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2)) + (-(sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) + (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) - sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]))*(-dt*sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]) + (-dt*sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) - dt*cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) + (dt*sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - dt*sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]))/(pow(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2) + pow((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) - (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) + sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2));
   out_4659436785194574136[7] = (-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]))*(-dt*sin(dt*state[6])*sin(dt*state[7])*cos(state[0])*cos(state[1]) + dt*sin(dt*state[6])*sin(dt*state[8])*sin(state[0])*cos(dt*state[7])*cos(state[1]) - dt*sin(dt*state[6])*sin(state[1])*cos(dt*state[7])*cos(dt*state[8]))/(pow(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2) + pow((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) - (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) + sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2)) + (-(sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) + (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) - sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]))*(-dt*sin(dt*state[7])*cos(dt*state[6])*cos(state[0])*cos(state[1]) + dt*sin(dt*state[8])*sin(state[0])*cos(dt*state[6])*cos(dt*state[7])*cos(state[1]) - dt*sin(state[1])*cos(dt*state[6])*cos(dt*state[7])*cos(dt*state[8]))/(pow(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2) + pow((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) - (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) + sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2));
   out_4659436785194574136[8] = ((dt*sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + dt*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (dt*sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - dt*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]))*(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]))/(pow(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2) + pow((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) - (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) + sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2)) + ((dt*sin(dt*state[6])*sin(dt*state[8]) + dt*sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) + (-dt*sin(dt*state[6])*cos(dt*state[8]) + dt*sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]))*(-(sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) + (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) - sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]))/(pow(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2) + pow((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) - (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) + sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2));
   out_4659436785194574136[9] = 0;
   out_4659436785194574136[10] = 0;
   out_4659436785194574136[11] = 0;
   out_4659436785194574136[12] = 0;
   out_4659436785194574136[13] = 0;
   out_4659436785194574136[14] = 0;
   out_4659436785194574136[15] = 0;
   out_4659436785194574136[16] = 0;
   out_4659436785194574136[17] = 0;
   out_4659436785194574136[18] = (-sin(dt*state[7])*sin(state[0])*cos(state[1]) - sin(dt*state[8])*cos(dt*state[7])*cos(state[0])*cos(state[1]))/sqrt(1 - pow(sin(dt*state[7])*cos(state[0])*cos(state[1]) - sin(dt*state[8])*sin(state[0])*cos(dt*state[7])*cos(state[1]) + sin(state[1])*cos(dt*state[7])*cos(dt*state[8]), 2));
   out_4659436785194574136[19] = (-sin(dt*state[7])*sin(state[1])*cos(state[0]) + sin(dt*state[8])*sin(state[0])*sin(state[1])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1]))/sqrt(1 - pow(sin(dt*state[7])*cos(state[0])*cos(state[1]) - sin(dt*state[8])*sin(state[0])*cos(dt*state[7])*cos(state[1]) + sin(state[1])*cos(dt*state[7])*cos(dt*state[8]), 2));
   out_4659436785194574136[20] = 0;
   out_4659436785194574136[21] = 0;
   out_4659436785194574136[22] = 0;
   out_4659436785194574136[23] = 0;
   out_4659436785194574136[24] = 0;
   out_4659436785194574136[25] = (dt*sin(dt*state[7])*sin(dt*state[8])*sin(state[0])*cos(state[1]) - dt*sin(dt*state[7])*sin(state[1])*cos(dt*state[8]) + dt*cos(dt*state[7])*cos(state[0])*cos(state[1]))/sqrt(1 - pow(sin(dt*state[7])*cos(state[0])*cos(state[1]) - sin(dt*state[8])*sin(state[0])*cos(dt*state[7])*cos(state[1]) + sin(state[1])*cos(dt*state[7])*cos(dt*state[8]), 2));
   out_4659436785194574136[26] = (-dt*sin(dt*state[8])*sin(state[1])*cos(dt*state[7]) - dt*sin(state[0])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]))/sqrt(1 - pow(sin(dt*state[7])*cos(state[0])*cos(state[1]) - sin(dt*state[8])*sin(state[0])*cos(dt*state[7])*cos(state[1]) + sin(state[1])*cos(dt*state[7])*cos(dt*state[8]), 2));
   out_4659436785194574136[27] = 0;
   out_4659436785194574136[28] = 0;
   out_4659436785194574136[29] = 0;
   out_4659436785194574136[30] = 0;
   out_4659436785194574136[31] = 0;
   out_4659436785194574136[32] = 0;
   out_4659436785194574136[33] = 0;
   out_4659436785194574136[34] = 0;
   out_4659436785194574136[35] = 0;
   out_4659436785194574136[36] = ((sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[7]))*((-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) - (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) - sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]))/(pow(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]), 2) + pow(-(-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]), 2)) + ((-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[7]))*(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]))/(pow(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]), 2) + pow(-(-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]), 2));
   out_4659436785194574136[37] = (-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]))*(-sin(dt*state[7])*sin(state[2])*cos(state[0])*cos(state[1]) + sin(dt*state[8])*sin(state[0])*sin(state[2])*cos(dt*state[7])*cos(state[1]) - sin(state[1])*sin(state[2])*cos(dt*state[7])*cos(dt*state[8]))/(pow(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]), 2) + pow(-(-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]), 2)) + ((-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) - (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) - sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]))*(-sin(dt*state[7])*cos(state[0])*cos(state[1])*cos(state[2]) + sin(dt*state[8])*sin(state[0])*cos(dt*state[7])*cos(state[1])*cos(state[2]) - sin(state[1])*cos(dt*state[7])*cos(dt*state[8])*cos(state[2]))/(pow(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]), 2) + pow(-(-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]), 2));
   out_4659436785194574136[38] = ((-sin(state[0])*sin(state[2]) - sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]))*(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]))/(pow(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]), 2) + pow(-(-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]), 2)) + ((-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (-sin(state[0])*sin(state[1])*sin(state[2]) - cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) - sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]))*((-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) - (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) - sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]))/(pow(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]), 2) + pow(-(-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]), 2));
   out_4659436785194574136[39] = 0;
   out_4659436785194574136[40] = 0;
   out_4659436785194574136[41] = 0;
   out_4659436785194574136[42] = 0;
   out_4659436785194574136[43] = (-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]))*(dt*(sin(state[0])*cos(state[2]) - sin(state[1])*sin(state[2])*cos(state[0]))*cos(dt*state[7]) - dt*(sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[7])*sin(dt*state[8]) - dt*sin(dt*state[7])*sin(state[2])*cos(dt*state[8])*cos(state[1]))/(pow(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]), 2) + pow(-(-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]), 2)) + ((-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) - (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) - sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]))*(dt*(-sin(state[0])*sin(state[2]) - sin(state[1])*cos(state[0])*cos(state[2]))*cos(dt*state[7]) - dt*(sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[7])*sin(dt*state[8]) - dt*sin(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]))/(pow(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]), 2) + pow(-(-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]), 2));
   out_4659436785194574136[44] = (dt*(sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*cos(dt*state[7])*cos(dt*state[8]) - dt*sin(dt*state[8])*sin(state[2])*cos(dt*state[7])*cos(state[1]))*(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]))/(pow(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]), 2) + pow(-(-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]), 2)) + (dt*(sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*cos(dt*state[7])*cos(dt*state[8]) - dt*sin(dt*state[8])*cos(dt*state[7])*cos(state[1])*cos(state[2]))*((-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) - (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) - sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]))/(pow(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]), 2) + pow(-(-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]), 2));
   out_4659436785194574136[45] = 0;
   out_4659436785194574136[46] = 0;
   out_4659436785194574136[47] = 0;
   out_4659436785194574136[48] = 0;
   out_4659436785194574136[49] = 0;
   out_4659436785194574136[50] = 0;
   out_4659436785194574136[51] = 0;
   out_4659436785194574136[52] = 0;
   out_4659436785194574136[53] = 0;
   out_4659436785194574136[54] = 0;
   out_4659436785194574136[55] = 0;
   out_4659436785194574136[56] = 0;
   out_4659436785194574136[57] = 1;
   out_4659436785194574136[58] = 0;
   out_4659436785194574136[59] = 0;
   out_4659436785194574136[60] = 0;
   out_4659436785194574136[61] = 0;
   out_4659436785194574136[62] = 0;
   out_4659436785194574136[63] = 0;
   out_4659436785194574136[64] = 0;
   out_4659436785194574136[65] = 0;
   out_4659436785194574136[66] = dt;
   out_4659436785194574136[67] = 0;
   out_4659436785194574136[68] = 0;
   out_4659436785194574136[69] = 0;
   out_4659436785194574136[70] = 0;
   out_4659436785194574136[71] = 0;
   out_4659436785194574136[72] = 0;
   out_4659436785194574136[73] = 0;
   out_4659436785194574136[74] = 0;
   out_4659436785194574136[75] = 0;
   out_4659436785194574136[76] = 1;
   out_4659436785194574136[77] = 0;
   out_4659436785194574136[78] = 0;
   out_4659436785194574136[79] = 0;
   out_4659436785194574136[80] = 0;
   out_4659436785194574136[81] = 0;
   out_4659436785194574136[82] = 0;
   out_4659436785194574136[83] = 0;
   out_4659436785194574136[84] = 0;
   out_4659436785194574136[85] = dt;
   out_4659436785194574136[86] = 0;
   out_4659436785194574136[87] = 0;
   out_4659436785194574136[88] = 0;
   out_4659436785194574136[89] = 0;
   out_4659436785194574136[90] = 0;
   out_4659436785194574136[91] = 0;
   out_4659436785194574136[92] = 0;
   out_4659436785194574136[93] = 0;
   out_4659436785194574136[94] = 0;
   out_4659436785194574136[95] = 1;
   out_4659436785194574136[96] = 0;
   out_4659436785194574136[97] = 0;
   out_4659436785194574136[98] = 0;
   out_4659436785194574136[99] = 0;
   out_4659436785194574136[100] = 0;
   out_4659436785194574136[101] = 0;
   out_4659436785194574136[102] = 0;
   out_4659436785194574136[103] = 0;
   out_4659436785194574136[104] = dt;
   out_4659436785194574136[105] = 0;
   out_4659436785194574136[106] = 0;
   out_4659436785194574136[107] = 0;
   out_4659436785194574136[108] = 0;
   out_4659436785194574136[109] = 0;
   out_4659436785194574136[110] = 0;
   out_4659436785194574136[111] = 0;
   out_4659436785194574136[112] = 0;
   out_4659436785194574136[113] = 0;
   out_4659436785194574136[114] = 1;
   out_4659436785194574136[115] = 0;
   out_4659436785194574136[116] = 0;
   out_4659436785194574136[117] = 0;
   out_4659436785194574136[118] = 0;
   out_4659436785194574136[119] = 0;
   out_4659436785194574136[120] = 0;
   out_4659436785194574136[121] = 0;
   out_4659436785194574136[122] = 0;
   out_4659436785194574136[123] = 0;
   out_4659436785194574136[124] = 0;
   out_4659436785194574136[125] = 0;
   out_4659436785194574136[126] = 0;
   out_4659436785194574136[127] = 0;
   out_4659436785194574136[128] = 0;
   out_4659436785194574136[129] = 0;
   out_4659436785194574136[130] = 0;
   out_4659436785194574136[131] = 0;
   out_4659436785194574136[132] = 0;
   out_4659436785194574136[133] = 1;
   out_4659436785194574136[134] = 0;
   out_4659436785194574136[135] = 0;
   out_4659436785194574136[136] = 0;
   out_4659436785194574136[137] = 0;
   out_4659436785194574136[138] = 0;
   out_4659436785194574136[139] = 0;
   out_4659436785194574136[140] = 0;
   out_4659436785194574136[141] = 0;
   out_4659436785194574136[142] = 0;
   out_4659436785194574136[143] = 0;
   out_4659436785194574136[144] = 0;
   out_4659436785194574136[145] = 0;
   out_4659436785194574136[146] = 0;
   out_4659436785194574136[147] = 0;
   out_4659436785194574136[148] = 0;
   out_4659436785194574136[149] = 0;
   out_4659436785194574136[150] = 0;
   out_4659436785194574136[151] = 0;
   out_4659436785194574136[152] = 1;
   out_4659436785194574136[153] = 0;
   out_4659436785194574136[154] = 0;
   out_4659436785194574136[155] = 0;
   out_4659436785194574136[156] = 0;
   out_4659436785194574136[157] = 0;
   out_4659436785194574136[158] = 0;
   out_4659436785194574136[159] = 0;
   out_4659436785194574136[160] = 0;
   out_4659436785194574136[161] = 0;
   out_4659436785194574136[162] = 0;
   out_4659436785194574136[163] = 0;
   out_4659436785194574136[164] = 0;
   out_4659436785194574136[165] = 0;
   out_4659436785194574136[166] = 0;
   out_4659436785194574136[167] = 0;
   out_4659436785194574136[168] = 0;
   out_4659436785194574136[169] = 0;
   out_4659436785194574136[170] = 0;
   out_4659436785194574136[171] = 1;
   out_4659436785194574136[172] = 0;
   out_4659436785194574136[173] = 0;
   out_4659436785194574136[174] = 0;
   out_4659436785194574136[175] = 0;
   out_4659436785194574136[176] = 0;
   out_4659436785194574136[177] = 0;
   out_4659436785194574136[178] = 0;
   out_4659436785194574136[179] = 0;
   out_4659436785194574136[180] = 0;
   out_4659436785194574136[181] = 0;
   out_4659436785194574136[182] = 0;
   out_4659436785194574136[183] = 0;
   out_4659436785194574136[184] = 0;
   out_4659436785194574136[185] = 0;
   out_4659436785194574136[186] = 0;
   out_4659436785194574136[187] = 0;
   out_4659436785194574136[188] = 0;
   out_4659436785194574136[189] = 0;
   out_4659436785194574136[190] = 1;
   out_4659436785194574136[191] = 0;
   out_4659436785194574136[192] = 0;
   out_4659436785194574136[193] = 0;
   out_4659436785194574136[194] = 0;
   out_4659436785194574136[195] = 0;
   out_4659436785194574136[196] = 0;
   out_4659436785194574136[197] = 0;
   out_4659436785194574136[198] = 0;
   out_4659436785194574136[199] = 0;
   out_4659436785194574136[200] = 0;
   out_4659436785194574136[201] = 0;
   out_4659436785194574136[202] = 0;
   out_4659436785194574136[203] = 0;
   out_4659436785194574136[204] = 0;
   out_4659436785194574136[205] = 0;
   out_4659436785194574136[206] = 0;
   out_4659436785194574136[207] = 0;
   out_4659436785194574136[208] = 0;
   out_4659436785194574136[209] = 1;
   out_4659436785194574136[210] = 0;
   out_4659436785194574136[211] = 0;
   out_4659436785194574136[212] = 0;
   out_4659436785194574136[213] = 0;
   out_4659436785194574136[214] = 0;
   out_4659436785194574136[215] = 0;
   out_4659436785194574136[216] = 0;
   out_4659436785194574136[217] = 0;
   out_4659436785194574136[218] = 0;
   out_4659436785194574136[219] = 0;
   out_4659436785194574136[220] = 0;
   out_4659436785194574136[221] = 0;
   out_4659436785194574136[222] = 0;
   out_4659436785194574136[223] = 0;
   out_4659436785194574136[224] = 0;
   out_4659436785194574136[225] = 0;
   out_4659436785194574136[226] = 0;
   out_4659436785194574136[227] = 0;
   out_4659436785194574136[228] = 1;
   out_4659436785194574136[229] = 0;
   out_4659436785194574136[230] = 0;
   out_4659436785194574136[231] = 0;
   out_4659436785194574136[232] = 0;
   out_4659436785194574136[233] = 0;
   out_4659436785194574136[234] = 0;
   out_4659436785194574136[235] = 0;
   out_4659436785194574136[236] = 0;
   out_4659436785194574136[237] = 0;
   out_4659436785194574136[238] = 0;
   out_4659436785194574136[239] = 0;
   out_4659436785194574136[240] = 0;
   out_4659436785194574136[241] = 0;
   out_4659436785194574136[242] = 0;
   out_4659436785194574136[243] = 0;
   out_4659436785194574136[244] = 0;
   out_4659436785194574136[245] = 0;
   out_4659436785194574136[246] = 0;
   out_4659436785194574136[247] = 1;
   out_4659436785194574136[248] = 0;
   out_4659436785194574136[249] = 0;
   out_4659436785194574136[250] = 0;
   out_4659436785194574136[251] = 0;
   out_4659436785194574136[252] = 0;
   out_4659436785194574136[253] = 0;
   out_4659436785194574136[254] = 0;
   out_4659436785194574136[255] = 0;
   out_4659436785194574136[256] = 0;
   out_4659436785194574136[257] = 0;
   out_4659436785194574136[258] = 0;
   out_4659436785194574136[259] = 0;
   out_4659436785194574136[260] = 0;
   out_4659436785194574136[261] = 0;
   out_4659436785194574136[262] = 0;
   out_4659436785194574136[263] = 0;
   out_4659436785194574136[264] = 0;
   out_4659436785194574136[265] = 0;
   out_4659436785194574136[266] = 1;
   out_4659436785194574136[267] = 0;
   out_4659436785194574136[268] = 0;
   out_4659436785194574136[269] = 0;
   out_4659436785194574136[270] = 0;
   out_4659436785194574136[271] = 0;
   out_4659436785194574136[272] = 0;
   out_4659436785194574136[273] = 0;
   out_4659436785194574136[274] = 0;
   out_4659436785194574136[275] = 0;
   out_4659436785194574136[276] = 0;
   out_4659436785194574136[277] = 0;
   out_4659436785194574136[278] = 0;
   out_4659436785194574136[279] = 0;
   out_4659436785194574136[280] = 0;
   out_4659436785194574136[281] = 0;
   out_4659436785194574136[282] = 0;
   out_4659436785194574136[283] = 0;
   out_4659436785194574136[284] = 0;
   out_4659436785194574136[285] = 1;
   out_4659436785194574136[286] = 0;
   out_4659436785194574136[287] = 0;
   out_4659436785194574136[288] = 0;
   out_4659436785194574136[289] = 0;
   out_4659436785194574136[290] = 0;
   out_4659436785194574136[291] = 0;
   out_4659436785194574136[292] = 0;
   out_4659436785194574136[293] = 0;
   out_4659436785194574136[294] = 0;
   out_4659436785194574136[295] = 0;
   out_4659436785194574136[296] = 0;
   out_4659436785194574136[297] = 0;
   out_4659436785194574136[298] = 0;
   out_4659436785194574136[299] = 0;
   out_4659436785194574136[300] = 0;
   out_4659436785194574136[301] = 0;
   out_4659436785194574136[302] = 0;
   out_4659436785194574136[303] = 0;
   out_4659436785194574136[304] = 1;
   out_4659436785194574136[305] = 0;
   out_4659436785194574136[306] = 0;
   out_4659436785194574136[307] = 0;
   out_4659436785194574136[308] = 0;
   out_4659436785194574136[309] = 0;
   out_4659436785194574136[310] = 0;
   out_4659436785194574136[311] = 0;
   out_4659436785194574136[312] = 0;
   out_4659436785194574136[313] = 0;
   out_4659436785194574136[314] = 0;
   out_4659436785194574136[315] = 0;
   out_4659436785194574136[316] = 0;
   out_4659436785194574136[317] = 0;
   out_4659436785194574136[318] = 0;
   out_4659436785194574136[319] = 0;
   out_4659436785194574136[320] = 0;
   out_4659436785194574136[321] = 0;
   out_4659436785194574136[322] = 0;
   out_4659436785194574136[323] = 1;
}
void h_4(double *state, double *unused, double *out_5387426915949419165) {
   out_5387426915949419165[0] = state[6] + state[9];
   out_5387426915949419165[1] = state[7] + state[10];
   out_5387426915949419165[2] = state[8] + state[11];
}
void H_4(double *state, double *unused, double *out_1509326268741595707) {
   out_1509326268741595707[0] = 0;
   out_1509326268741595707[1] = 0;
   out_1509326268741595707[2] = 0;
   out_1509326268741595707[3] = 0;
   out_1509326268741595707[4] = 0;
   out_1509326268741595707[5] = 0;
   out_1509326268741595707[6] = 1;
   out_1509326268741595707[7] = 0;
   out_1509326268741595707[8] = 0;
   out_1509326268741595707[9] = 1;
   out_1509326268741595707[10] = 0;
   out_1509326268741595707[11] = 0;
   out_1509326268741595707[12] = 0;
   out_1509326268741595707[13] = 0;
   out_1509326268741595707[14] = 0;
   out_1509326268741595707[15] = 0;
   out_1509326268741595707[16] = 0;
   out_1509326268741595707[17] = 0;
   out_1509326268741595707[18] = 0;
   out_1509326268741595707[19] = 0;
   out_1509326268741595707[20] = 0;
   out_1509326268741595707[21] = 0;
   out_1509326268741595707[22] = 0;
   out_1509326268741595707[23] = 0;
   out_1509326268741595707[24] = 0;
   out_1509326268741595707[25] = 1;
   out_1509326268741595707[26] = 0;
   out_1509326268741595707[27] = 0;
   out_1509326268741595707[28] = 1;
   out_1509326268741595707[29] = 0;
   out_1509326268741595707[30] = 0;
   out_1509326268741595707[31] = 0;
   out_1509326268741595707[32] = 0;
   out_1509326268741595707[33] = 0;
   out_1509326268741595707[34] = 0;
   out_1509326268741595707[35] = 0;
   out_1509326268741595707[36] = 0;
   out_1509326268741595707[37] = 0;
   out_1509326268741595707[38] = 0;
   out_1509326268741595707[39] = 0;
   out_1509326268741595707[40] = 0;
   out_1509326268741595707[41] = 0;
   out_1509326268741595707[42] = 0;
   out_1509326268741595707[43] = 0;
   out_1509326268741595707[44] = 1;
   out_1509326268741595707[45] = 0;
   out_1509326268741595707[46] = 0;
   out_1509326268741595707[47] = 1;
   out_1509326268741595707[48] = 0;
   out_1509326268741595707[49] = 0;
   out_1509326268741595707[50] = 0;
   out_1509326268741595707[51] = 0;
   out_1509326268741595707[52] = 0;
   out_1509326268741595707[53] = 0;
}
void h_10(double *state, double *unused, double *out_3076418705212580679) {
   out_3076418705212580679[0] = 9.8100000000000005*sin(state[1]) - state[4]*state[8] + state[5]*state[7] + state[12] + state[15];
   out_3076418705212580679[1] = -9.8100000000000005*sin(state[0])*cos(state[1]) + state[3]*state[8] - state[5]*state[6] + state[13] + state[16];
   out_3076418705212580679[2] = -9.8100000000000005*cos(state[0])*cos(state[1]) - state[3]*state[7] + state[4]*state[6] + state[14] + state[17];
}
void H_10(double *state, double *unused, double *out_3908091414979888257) {
   out_3908091414979888257[0] = 0;
   out_3908091414979888257[1] = 9.8100000000000005*cos(state[1]);
   out_3908091414979888257[2] = 0;
   out_3908091414979888257[3] = 0;
   out_3908091414979888257[4] = -state[8];
   out_3908091414979888257[5] = state[7];
   out_3908091414979888257[6] = 0;
   out_3908091414979888257[7] = state[5];
   out_3908091414979888257[8] = -state[4];
   out_3908091414979888257[9] = 0;
   out_3908091414979888257[10] = 0;
   out_3908091414979888257[11] = 0;
   out_3908091414979888257[12] = 1;
   out_3908091414979888257[13] = 0;
   out_3908091414979888257[14] = 0;
   out_3908091414979888257[15] = 1;
   out_3908091414979888257[16] = 0;
   out_3908091414979888257[17] = 0;
   out_3908091414979888257[18] = -9.8100000000000005*cos(state[0])*cos(state[1]);
   out_3908091414979888257[19] = 9.8100000000000005*sin(state[0])*sin(state[1]);
   out_3908091414979888257[20] = 0;
   out_3908091414979888257[21] = state[8];
   out_3908091414979888257[22] = 0;
   out_3908091414979888257[23] = -state[6];
   out_3908091414979888257[24] = -state[5];
   out_3908091414979888257[25] = 0;
   out_3908091414979888257[26] = state[3];
   out_3908091414979888257[27] = 0;
   out_3908091414979888257[28] = 0;
   out_3908091414979888257[29] = 0;
   out_3908091414979888257[30] = 0;
   out_3908091414979888257[31] = 1;
   out_3908091414979888257[32] = 0;
   out_3908091414979888257[33] = 0;
   out_3908091414979888257[34] = 1;
   out_3908091414979888257[35] = 0;
   out_3908091414979888257[36] = 9.8100000000000005*sin(state[0])*cos(state[1]);
   out_3908091414979888257[37] = 9.8100000000000005*sin(state[1])*cos(state[0]);
   out_3908091414979888257[38] = 0;
   out_3908091414979888257[39] = -state[7];
   out_3908091414979888257[40] = state[6];
   out_3908091414979888257[41] = 0;
   out_3908091414979888257[42] = state[4];
   out_3908091414979888257[43] = -state[3];
   out_3908091414979888257[44] = 0;
   out_3908091414979888257[45] = 0;
   out_3908091414979888257[46] = 0;
   out_3908091414979888257[47] = 0;
   out_3908091414979888257[48] = 0;
   out_3908091414979888257[49] = 0;
   out_3908091414979888257[50] = 1;
   out_3908091414979888257[51] = 0;
   out_3908091414979888257[52] = 0;
   out_3908091414979888257[53] = 1;
}
void h_13(double *state, double *unused, double *out_3476248628309490713) {
   out_3476248628309490713[0] = state[3];
   out_3476248628309490713[1] = state[4];
   out_3476248628309490713[2] = state[5];
}
void H_13(double *state, double *unused, double *out_2073928188423439811) {
   out_2073928188423439811[0] = 0;
   out_2073928188423439811[1] = 0;
   out_2073928188423439811[2] = 0;
   out_2073928188423439811[3] = 1;
   out_2073928188423439811[4] = 0;
   out_2073928188423439811[5] = 0;
   out_2073928188423439811[6] = 0;
   out_2073928188423439811[7] = 0;
   out_2073928188423439811[8] = 0;
   out_2073928188423439811[9] = 0;
   out_2073928188423439811[10] = 0;
   out_2073928188423439811[11] = 0;
   out_2073928188423439811[12] = 0;
   out_2073928188423439811[13] = 0;
   out_2073928188423439811[14] = 0;
   out_2073928188423439811[15] = 0;
   out_2073928188423439811[16] = 0;
   out_2073928188423439811[17] = 0;
   out_2073928188423439811[18] = 0;
   out_2073928188423439811[19] = 0;
   out_2073928188423439811[20] = 0;
   out_2073928188423439811[21] = 0;
   out_2073928188423439811[22] = 1;
   out_2073928188423439811[23] = 0;
   out_2073928188423439811[24] = 0;
   out_2073928188423439811[25] = 0;
   out_2073928188423439811[26] = 0;
   out_2073928188423439811[27] = 0;
   out_2073928188423439811[28] = 0;
   out_2073928188423439811[29] = 0;
   out_2073928188423439811[30] = 0;
   out_2073928188423439811[31] = 0;
   out_2073928188423439811[32] = 0;
   out_2073928188423439811[33] = 0;
   out_2073928188423439811[34] = 0;
   out_2073928188423439811[35] = 0;
   out_2073928188423439811[36] = 0;
   out_2073928188423439811[37] = 0;
   out_2073928188423439811[38] = 0;
   out_2073928188423439811[39] = 0;
   out_2073928188423439811[40] = 0;
   out_2073928188423439811[41] = 1;
   out_2073928188423439811[42] = 0;
   out_2073928188423439811[43] = 0;
   out_2073928188423439811[44] = 0;
   out_2073928188423439811[45] = 0;
   out_2073928188423439811[46] = 0;
   out_2073928188423439811[47] = 0;
   out_2073928188423439811[48] = 0;
   out_2073928188423439811[49] = 0;
   out_2073928188423439811[50] = 0;
   out_2073928188423439811[51] = 0;
   out_2073928188423439811[52] = 0;
   out_2073928188423439811[53] = 0;
}
void h_14(double *state, double *unused, double *out_761387274690792731) {
   out_761387274690792731[0] = state[6];
   out_761387274690792731[1] = state[7];
   out_761387274690792731[2] = state[8];
}
void H_14(double *state, double *unused, double *out_1573462163553776589) {
   out_1573462163553776589[0] = 0;
   out_1573462163553776589[1] = 0;
   out_1573462163553776589[2] = 0;
   out_1573462163553776589[3] = 0;
   out_1573462163553776589[4] = 0;
   out_1573462163553776589[5] = 0;
   out_1573462163553776589[6] = 1;
   out_1573462163553776589[7] = 0;
   out_1573462163553776589[8] = 0;
   out_1573462163553776589[9] = 0;
   out_1573462163553776589[10] = 0;
   out_1573462163553776589[11] = 0;
   out_1573462163553776589[12] = 0;
   out_1573462163553776589[13] = 0;
   out_1573462163553776589[14] = 0;
   out_1573462163553776589[15] = 0;
   out_1573462163553776589[16] = 0;
   out_1573462163553776589[17] = 0;
   out_1573462163553776589[18] = 0;
   out_1573462163553776589[19] = 0;
   out_1573462163553776589[20] = 0;
   out_1573462163553776589[21] = 0;
   out_1573462163553776589[22] = 0;
   out_1573462163553776589[23] = 0;
   out_1573462163553776589[24] = 0;
   out_1573462163553776589[25] = 1;
   out_1573462163553776589[26] = 0;
   out_1573462163553776589[27] = 0;
   out_1573462163553776589[28] = 0;
   out_1573462163553776589[29] = 0;
   out_1573462163553776589[30] = 0;
   out_1573462163553776589[31] = 0;
   out_1573462163553776589[32] = 0;
   out_1573462163553776589[33] = 0;
   out_1573462163553776589[34] = 0;
   out_1573462163553776589[35] = 0;
   out_1573462163553776589[36] = 0;
   out_1573462163553776589[37] = 0;
   out_1573462163553776589[38] = 0;
   out_1573462163553776589[39] = 0;
   out_1573462163553776589[40] = 0;
   out_1573462163553776589[41] = 0;
   out_1573462163553776589[42] = 0;
   out_1573462163553776589[43] = 0;
   out_1573462163553776589[44] = 1;
   out_1573462163553776589[45] = 0;
   out_1573462163553776589[46] = 0;
   out_1573462163553776589[47] = 0;
   out_1573462163553776589[48] = 0;
   out_1573462163553776589[49] = 0;
   out_1573462163553776589[50] = 0;
   out_1573462163553776589[51] = 0;
   out_1573462163553776589[52] = 0;
   out_1573462163553776589[53] = 0;
}
#include <eigen3/Eigen/Dense>
#include <iostream>

typedef Eigen::Matrix<double, DIM, DIM, Eigen::RowMajor> DDM;
typedef Eigen::Matrix<double, EDIM, EDIM, Eigen::RowMajor> EEM;
typedef Eigen::Matrix<double, DIM, EDIM, Eigen::RowMajor> DEM;

void predict(double *in_x, double *in_P, double *in_Q, double dt) {
  typedef Eigen::Matrix<double, MEDIM, MEDIM, Eigen::RowMajor> RRM;

  double nx[DIM] = {0};
  double in_F[EDIM*EDIM] = {0};

  // functions from sympy
  f_fun(in_x, dt, nx);
  F_fun(in_x, dt, in_F);


  EEM F(in_F);
  EEM P(in_P);
  EEM Q(in_Q);

  RRM F_main = F.topLeftCorner(MEDIM, MEDIM);
  P.topLeftCorner(MEDIM, MEDIM) = (F_main * P.topLeftCorner(MEDIM, MEDIM)) * F_main.transpose();
  P.topRightCorner(MEDIM, EDIM - MEDIM) = F_main * P.topRightCorner(MEDIM, EDIM - MEDIM);
  P.bottomLeftCorner(EDIM - MEDIM, MEDIM) = P.bottomLeftCorner(EDIM - MEDIM, MEDIM) * F_main.transpose();

  P = P + dt*Q;

  // copy out state
  memcpy(in_x, nx, DIM * sizeof(double));
  memcpy(in_P, P.data(), EDIM * EDIM * sizeof(double));
}

// note: extra_args dim only correct when null space projecting
// otherwise 1
template <int ZDIM, int EADIM, bool MAHA_TEST>
void update(double *in_x, double *in_P, Hfun h_fun, Hfun H_fun, Hfun Hea_fun, double *in_z, double *in_R, double *in_ea, double MAHA_THRESHOLD) {
  typedef Eigen::Matrix<double, ZDIM, ZDIM, Eigen::RowMajor> ZZM;
  typedef Eigen::Matrix<double, ZDIM, DIM, Eigen::RowMajor> ZDM;
  typedef Eigen::Matrix<double, Eigen::Dynamic, EDIM, Eigen::RowMajor> XEM;
  //typedef Eigen::Matrix<double, EDIM, ZDIM, Eigen::RowMajor> EZM;
  typedef Eigen::Matrix<double, Eigen::Dynamic, 1> X1M;
  typedef Eigen::Matrix<double, Eigen::Dynamic, Eigen::Dynamic, Eigen::RowMajor> XXM;

  double in_hx[ZDIM] = {0};
  double in_H[ZDIM * DIM] = {0};
  double in_H_mod[EDIM * DIM] = {0};
  double delta_x[EDIM] = {0};
  double x_new[DIM] = {0};


  // state x, P
  Eigen::Matrix<double, ZDIM, 1> z(in_z);
  EEM P(in_P);
  ZZM pre_R(in_R);

  // functions from sympy
  h_fun(in_x, in_ea, in_hx);
  H_fun(in_x, in_ea, in_H);
  ZDM pre_H(in_H);

  // get y (y = z - hx)
  Eigen::Matrix<double, ZDIM, 1> pre_y(in_hx); pre_y = z - pre_y;
  X1M y; XXM H; XXM R;
  if (Hea_fun){
    typedef Eigen::Matrix<double, ZDIM, EADIM, Eigen::RowMajor> ZAM;
    double in_Hea[ZDIM * EADIM] = {0};
    Hea_fun(in_x, in_ea, in_Hea);
    ZAM Hea(in_Hea);
    XXM A = Hea.transpose().fullPivLu().kernel();


    y = A.transpose() * pre_y;
    H = A.transpose() * pre_H;
    R = A.transpose() * pre_R * A;
  } else {
    y = pre_y;
    H = pre_H;
    R = pre_R;
  }
  // get modified H
  H_mod_fun(in_x, in_H_mod);
  DEM H_mod(in_H_mod);
  XEM H_err = H * H_mod;

  // Do mahalobis distance test
  if (MAHA_TEST){
    XXM a = (H_err * P * H_err.transpose() + R).inverse();
    double maha_dist = y.transpose() * a * y;
    if (maha_dist > MAHA_THRESHOLD){
      R = 1.0e16 * R;
    }
  }

  // Outlier resilient weighting
  double weight = 1;//(1.5)/(1 + y.squaredNorm()/R.sum());

  // kalman gains and I_KH
  XXM S = ((H_err * P) * H_err.transpose()) + R/weight;
  XEM KT = S.fullPivLu().solve(H_err * P.transpose());
  //EZM K = KT.transpose(); TODO: WHY DOES THIS NOT COMPILE?
  //EZM K = S.fullPivLu().solve(H_err * P.transpose()).transpose();
  //std::cout << "Here is the matrix rot:\n" << K << std::endl;
  EEM I_KH = Eigen::Matrix<double, EDIM, EDIM>::Identity() - (KT.transpose() * H_err);

  // update state by injecting dx
  Eigen::Matrix<double, EDIM, 1> dx(delta_x);
  dx  = (KT.transpose() * y);
  memcpy(delta_x, dx.data(), EDIM * sizeof(double));
  err_fun(in_x, delta_x, x_new);
  Eigen::Matrix<double, DIM, 1> x(x_new);

  // update cov
  P = ((I_KH * P) * I_KH.transpose()) + ((KT.transpose() * R) * KT);

  // copy out state
  memcpy(in_x, x.data(), DIM * sizeof(double));
  memcpy(in_P, P.data(), EDIM * EDIM * sizeof(double));
  memcpy(in_z, y.data(), y.rows() * sizeof(double));
}




}
extern "C" {

void pose_update_4(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<3, 3, 0>(in_x, in_P, h_4, H_4, NULL, in_z, in_R, in_ea, MAHA_THRESH_4);
}
void pose_update_10(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<3, 3, 0>(in_x, in_P, h_10, H_10, NULL, in_z, in_R, in_ea, MAHA_THRESH_10);
}
void pose_update_13(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<3, 3, 0>(in_x, in_P, h_13, H_13, NULL, in_z, in_R, in_ea, MAHA_THRESH_13);
}
void pose_update_14(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<3, 3, 0>(in_x, in_P, h_14, H_14, NULL, in_z, in_R, in_ea, MAHA_THRESH_14);
}
void pose_err_fun(double *nom_x, double *delta_x, double *out_6490590167745645803) {
  err_fun(nom_x, delta_x, out_6490590167745645803);
}
void pose_inv_err_fun(double *nom_x, double *true_x, double *out_8208015593658286891) {
  inv_err_fun(nom_x, true_x, out_8208015593658286891);
}
void pose_H_mod_fun(double *state, double *out_3329024994647892568) {
  H_mod_fun(state, out_3329024994647892568);
}
void pose_f_fun(double *state, double dt, double *out_308354292109083316) {
  f_fun(state,  dt, out_308354292109083316);
}
void pose_F_fun(double *state, double dt, double *out_4659436785194574136) {
  F_fun(state,  dt, out_4659436785194574136);
}
void pose_h_4(double *state, double *unused, double *out_5387426915949419165) {
  h_4(state, unused, out_5387426915949419165);
}
void pose_H_4(double *state, double *unused, double *out_1509326268741595707) {
  H_4(state, unused, out_1509326268741595707);
}
void pose_h_10(double *state, double *unused, double *out_3076418705212580679) {
  h_10(state, unused, out_3076418705212580679);
}
void pose_H_10(double *state, double *unused, double *out_3908091414979888257) {
  H_10(state, unused, out_3908091414979888257);
}
void pose_h_13(double *state, double *unused, double *out_3476248628309490713) {
  h_13(state, unused, out_3476248628309490713);
}
void pose_H_13(double *state, double *unused, double *out_2073928188423439811) {
  H_13(state, unused, out_2073928188423439811);
}
void pose_h_14(double *state, double *unused, double *out_761387274690792731) {
  h_14(state, unused, out_761387274690792731);
}
void pose_H_14(double *state, double *unused, double *out_1573462163553776589) {
  H_14(state, unused, out_1573462163553776589);
}
void pose_predict(double *in_x, double *in_P, double *in_Q, double dt) {
  predict(in_x, in_P, in_Q, dt);
}
}

const EKF pose = {
  .name = "pose",
  .kinds = { 4, 10, 13, 14 },
  .feature_kinds = {  },
  .f_fun = pose_f_fun,
  .F_fun = pose_F_fun,
  .err_fun = pose_err_fun,
  .inv_err_fun = pose_inv_err_fun,
  .H_mod_fun = pose_H_mod_fun,
  .predict = pose_predict,
  .hs = {
    { 4, pose_h_4 },
    { 10, pose_h_10 },
    { 13, pose_h_13 },
    { 14, pose_h_14 },
  },
  .Hs = {
    { 4, pose_H_4 },
    { 10, pose_H_10 },
    { 13, pose_H_13 },
    { 14, pose_H_14 },
  },
  .updates = {
    { 4, pose_update_4 },
    { 10, pose_update_10 },
    { 13, pose_update_13 },
    { 14, pose_update_14 },
  },
  .Hes = {
  },
  .sets = {
  },
  .extra_routines = {
  },
};

ekf_lib_init(pose)
