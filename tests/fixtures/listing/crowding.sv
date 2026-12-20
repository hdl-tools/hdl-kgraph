// #234: one wide fan-out must not crowd distinct launch processes out of the
// 50 listed CDC entries. One clk_a process launches 60 registers (named to
// sort first), all captured unsynchronized in clk_b; a second clk_a process
// launches `key_q` into the same clock pair, and the wide process also
// reaches clk_c once. Cut by group alone, `key_q` sorted after a_00..a_59
// in its (clk_a -> clk_b) group and fell outside the list.
module listing_crowd(input logic clk_a, input logic clk_b, input logic clk_c,
                     input logic [59:0] d, input logic k,
                     output logic [59:0] y, output logic z, output logic c_q);
  logic a_00, a_01, a_02, a_03, a_04, a_05, a_06, a_07, a_08, a_09, a_10, a_11, a_12, a_13, a_14, a_15, a_16, a_17, a_18, a_19, a_20, a_21, a_22, a_23, a_24, a_25, a_26, a_27, a_28, a_29, a_30, a_31, a_32, a_33, a_34, a_35, a_36, a_37, a_38, a_39, a_40, a_41, a_42, a_43, a_44, a_45, a_46, a_47, a_48, a_49, a_50, a_51, a_52, a_53, a_54, a_55, a_56, a_57, a_58, a_59;
  logic key_q;
  // The wide fan-out: one launch process.
  always_ff @(posedge clk_a) begin
    a_00 <= d[0];
    a_01 <= d[1];
    a_02 <= d[2];
    a_03 <= d[3];
    a_04 <= d[4];
    a_05 <= d[5];
    a_06 <= d[6];
    a_07 <= d[7];
    a_08 <= d[8];
    a_09 <= d[9];
    a_10 <= d[10];
    a_11 <= d[11];
    a_12 <= d[12];
    a_13 <= d[13];
    a_14 <= d[14];
    a_15 <= d[15];
    a_16 <= d[16];
    a_17 <= d[17];
    a_18 <= d[18];
    a_19 <= d[19];
    a_20 <= d[20];
    a_21 <= d[21];
    a_22 <= d[22];
    a_23 <= d[23];
    a_24 <= d[24];
    a_25 <= d[25];
    a_26 <= d[26];
    a_27 <= d[27];
    a_28 <= d[28];
    a_29 <= d[29];
    a_30 <= d[30];
    a_31 <= d[31];
    a_32 <= d[32];
    a_33 <= d[33];
    a_34 <= d[34];
    a_35 <= d[35];
    a_36 <= d[36];
    a_37 <= d[37];
    a_38 <= d[38];
    a_39 <= d[39];
    a_40 <= d[40];
    a_41 <= d[41];
    a_42 <= d[42];
    a_43 <= d[43];
    a_44 <= d[44];
    a_45 <= d[45];
    a_46 <= d[46];
    a_47 <= d[47];
    a_48 <= d[48];
    a_49 <= d[49];
    a_50 <= d[50];
    a_51 <= d[51];
    a_52 <= d[52];
    a_53 <= d[53];
    a_54 <= d[54];
    a_55 <= d[55];
    a_56 <= d[56];
    a_57 <= d[57];
    a_58 <= d[58];
    a_59 <= d[59];
  end
  // A distinct launch process into the same clock pair.
  always_ff @(posedge clk_a) key_q <= k;
  // Captured unsynchronized in clk_b.
  always_ff @(posedge clk_b) begin
    y[0] <= a_00;
    y[1] <= a_01;
    y[2] <= a_02;
    y[3] <= a_03;
    y[4] <= a_04;
    y[5] <= a_05;
    y[6] <= a_06;
    y[7] <= a_07;
    y[8] <= a_08;
    y[9] <= a_09;
    y[10] <= a_10;
    y[11] <= a_11;
    y[12] <= a_12;
    y[13] <= a_13;
    y[14] <= a_14;
    y[15] <= a_15;
    y[16] <= a_16;
    y[17] <= a_17;
    y[18] <= a_18;
    y[19] <= a_19;
    y[20] <= a_20;
    y[21] <= a_21;
    y[22] <= a_22;
    y[23] <= a_23;
    y[24] <= a_24;
    y[25] <= a_25;
    y[26] <= a_26;
    y[27] <= a_27;
    y[28] <= a_28;
    y[29] <= a_29;
    y[30] <= a_30;
    y[31] <= a_31;
    y[32] <= a_32;
    y[33] <= a_33;
    y[34] <= a_34;
    y[35] <= a_35;
    y[36] <= a_36;
    y[37] <= a_37;
    y[38] <= a_38;
    y[39] <= a_39;
    y[40] <= a_40;
    y[41] <= a_41;
    y[42] <= a_42;
    y[43] <= a_43;
    y[44] <= a_44;
    y[45] <= a_45;
    y[46] <= a_46;
    y[47] <= a_47;
    y[48] <= a_48;
    y[49] <= a_49;
    y[50] <= a_50;
    y[51] <= a_51;
    y[52] <= a_52;
    y[53] <= a_53;
    y[54] <= a_54;
    y[55] <= a_55;
    y[56] <= a_56;
    y[57] <= a_57;
    y[58] <= a_58;
    y[59] <= a_59;
    z <= key_q;
  end
  // The wide process also reaches a second capture clock.
  always_ff @(posedge clk_c) c_q <= a_59;
endmodule
