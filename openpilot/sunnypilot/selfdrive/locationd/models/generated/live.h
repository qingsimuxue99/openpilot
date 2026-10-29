#pragma once
#include "rednose/helpers/ekf.h"
extern "C" {
void live_update_4(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_9(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_10(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_12(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_35(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_32(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_13(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_14(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_33(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_H(double *in_vec, double *out_305777719967392249);
void live_err_fun(double *nom_x, double *delta_x, double *out_5520248226062686441);
void live_inv_err_fun(double *nom_x, double *true_x, double *out_5985763307709914572);
void live_H_mod_fun(double *state, double *out_8729454736066115711);
void live_f_fun(double *state, double dt, double *out_2428210547797825569);
void live_F_fun(double *state, double dt, double *out_5275162375975119522);
void live_h_4(double *state, double *unused, double *out_8872948241916518285);
void live_H_4(double *state, double *unused, double *out_7696381434518287872);
void live_h_9(double *state, double *unused, double *out_7508691585090708202);
void live_H_9(double *state, double *unused, double *out_7937571081147878517);
void live_h_10(double *state, double *unused, double *out_396604753940365928);
void live_H_10(double *state, double *unused, double *out_5869226745790176102);
void live_h_12(double *state, double *unused, double *out_1762185433508355748);
void live_H_12(double *state, double *unused, double *out_5730906231159301949);
void live_h_35(double *state, double *unused, double *out_4953848926810243648);
void live_H_35(double *state, double *unused, double *out_7383700581818656368);
void live_h_32(double *state, double *unused, double *out_8666789139655698130);
void live_H_32(double *state, double *unused, double *out_8176562069042440752);
void live_h_13(double *state, double *unused, double *out_4480782983698130169);
void live_H_13(double *state, double *unused, double *out_824918225400727962);
void live_h_14(double *state, double *unused, double *out_7508691585090708202);
void live_H_14(double *state, double *unused, double *out_7937571081147878517);
void live_h_33(double *state, double *unused, double *out_3767673516740065390);
void live_H_33(double *state, double *unused, double *out_4233143577179798764);
void live_predict(double *in_x, double *in_P, double *in_Q, double dt);
}