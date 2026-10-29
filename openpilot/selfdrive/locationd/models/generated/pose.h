#pragma once
#include "rednose/helpers/ekf.h"
extern "C" {
void pose_update_4(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void pose_update_10(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void pose_update_13(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void pose_update_14(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void pose_err_fun(double *nom_x, double *delta_x, double *out_6490590167745645803);
void pose_inv_err_fun(double *nom_x, double *true_x, double *out_8208015593658286891);
void pose_H_mod_fun(double *state, double *out_3329024994647892568);
void pose_f_fun(double *state, double dt, double *out_308354292109083316);
void pose_F_fun(double *state, double dt, double *out_4659436785194574136);
void pose_h_4(double *state, double *unused, double *out_5387426915949419165);
void pose_H_4(double *state, double *unused, double *out_1509326268741595707);
void pose_h_10(double *state, double *unused, double *out_3076418705212580679);
void pose_H_10(double *state, double *unused, double *out_3908091414979888257);
void pose_h_13(double *state, double *unused, double *out_3476248628309490713);
void pose_H_13(double *state, double *unused, double *out_2073928188423439811);
void pose_h_14(double *state, double *unused, double *out_761387274690792731);
void pose_H_14(double *state, double *unused, double *out_1573462163553776589);
void pose_predict(double *in_x, double *in_P, double *in_Q, double dt);
}