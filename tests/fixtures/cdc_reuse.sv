// #196/#197: one CDC module reused under several parents, on several clock
// pairs, inside an SoC that two tops instantiate. A testbench ties two of the
// SoC's clock ports (as cdc_multi_top.sv does), so the SoC is analysed per
// instance path (#180) and every crossing is found once per top.
//
// The rp_fifo crossing is one grouped entry (#193). It must list the real
// clocks it connects, named by declaration (rp_soc.x_clk -> rp_soc.y_clk ...),
// counted, not one pair per top (#196); and its paths must spread across the
// three parents (u_bank0, u_bank1, the SoC itself) rather than fill the list
// with the siblings of one bank, with the truncation marked (#197).
module rp_fifo (
    input  logic wr_clk_i,
    input  logic rd_clk_i,
    input  logic d_i,
    output logic q_o
);
  logic w_q, r_q;
  always_ff @(posedge wr_clk_i) w_q <= d_i;
  always_ff @(posedge rd_clk_i) r_q <= w_q;  // unsynchronized crossing
  assign q_o = r_q;
endmodule

module rp_bank (
    input  logic a_clk,
    input  logic b_clk,
    input  logic d_i,
    output logic q_o
);
  logic q0, q1, q2;
  rp_fifo u_f0 (.wr_clk_i(a_clk), .rd_clk_i(b_clk), .d_i(d_i), .q_o(q0));
  rp_fifo u_f1 (.wr_clk_i(a_clk), .rd_clk_i(b_clk), .d_i(d_i), .q_o(q1));
  rp_fifo u_f2 (.wr_clk_i(a_clk), .rd_clk_i(b_clk), .d_i(d_i), .q_o(q2));
  assign q_o = q0 ^ q1 ^ q2;
endmodule

module rp_soc (
    input  logic x_clk,
    input  logic y_clk,
    input  logic z_clk,
    input  logic d_i,
    output logic q_o
);
  logic q0, q1, q2;
  rp_bank u_bank0 (.a_clk(x_clk), .b_clk(y_clk), .d_i(d_i), .q_o(q0));
  rp_bank u_bank1 (.a_clk(y_clk), .b_clk(z_clk), .d_i(d_i), .q_o(q1));
  rp_fifo u_solo (.wr_clk_i(z_clk), .rd_clk_i(x_clk), .d_i(d_i), .q_o(q2));
  assign q_o = q0 ^ q1 ^ q2;
endmodule

module rp_top_a (
    input  logic c1,
    input  logic c2,
    input  logic c3,
    input  logic d,
    output logic q
);
  rp_soc u_soc (.x_clk(c1), .y_clk(c2), .z_clk(c3), .d_i(d), .q_o(q));
endmodule

module rp_top_b (
    input  logic sys_clk,
    input  logic cpu_clk,
    input  logic io_clk,
    input  logic d,
    output logic q
);
  rp_soc u_soc (.x_clk(sys_clk), .y_clk(cpu_clk), .z_clk(io_clk), .d_i(d), .q_o(q));
endmodule

module rp_tb_tied (
    input  logic clk,
    input  logic d,
    output logic q
);
  rp_soc u_soc (.x_clk(clk), .y_clk(clk), .z_clk(clk), .d_i(d), .q_o(q));
endmodule
