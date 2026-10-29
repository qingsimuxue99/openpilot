#pragma once
#include "rednose/helpers/ekf.h"
extern "C" {
void car_update_25(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_24(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_30(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_26(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_27(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_29(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_28(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_31(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_err_fun(double *nom_x, double *delta_x, double *out_7979324939541853896);
void car_inv_err_fun(double *nom_x, double *true_x, double *out_6825817899649793012);
void car_H_mod_fun(double *state, double *out_3435130744120848087);
void car_f_fun(double *state, double dt, double *out_5501997988744124198);
void car_F_fun(double *state, double dt, double *out_4747949204086462917);
void car_h_25(double *state, double *unused, double *out_8070285349621393630);
void car_H_25(double *state, double *unused, double *out_7090275296614843724);
void car_h_24(double *state, double *unused, double *out_3402588127386679934);
void car_H_24(double *state, double *unused, double *out_3532349697812520588);
void car_h_30(double *state, double *unused, double *out_3409143559407125492);
void car_H_30(double *state, double *unused, double *out_4571942338107595097);
void car_h_26(double *state, double *unused, double *out_8410816827067971137);
void car_H_26(double *state, double *unused, double *out_7614965458220651668);
void car_h_27(double *state, double *unused, double *out_4498173236529442898);
void car_H_27(double *state, double *unused, double *out_6746705649908020008);
void car_h_29(double *state, double *unused, double *out_4352653412308787927);
void car_H_29(double *state, double *unused, double *out_4061710993793202913);
void car_h_28(double *state, double *unused, double *out_503500031131402747);
void car_H_28(double *state, double *unused, double *out_9144110010862733487);
void car_h_31(double *state, double *unused, double *out_1736581247369616102);
void car_H_31(double *state, double *unused, double *out_6988757355987300192);
void car_predict(double *in_x, double *in_P, double *in_Q, double dt);
void car_set_rotational_inertia(double x);
void car_set_center_to_front(double x);
void car_set_center_to_rear(double x);
void car_set_stiffness_front(double x);
void car_set_stiffness_rear(double x);
}