// #210: one clock declared under several tops, and clocks that only look alike.
//
// cf_soc is the design. Its shared synchronizer cf_sync is instantiated on
// both clock orders, so the SoC is analysed per instance path (#180) and each
// top's own clock net is a domain of its own. Folded, one entry per clock:
//
// * io_clk_i — cf_tb_a.io_clk_i, cf_tb_b.io_clk_i, and cf_soc.io_clk_i
//              under cf_fpga (which ties the port off, so the SoC's
//              own port is the root there): all clock exactly cf_soc's
//              io-side processes, and no elaboration holds two of them.
// * sys_clk  — cf_tb_a.sys_clk, cf_tb_b.sys_clk (cf_fpga names it fpga_clk,
//              so its entry differs by name and stays apart).
//
// Not folded:
//
// * cf_tb_x.clk / cf_tb_y.clk — two testbenches' unrelated `clk`s, same name
//   and counts, but each clocks its own register.
// * cf_cache_a.gclk / cf_cache_b.gclk — same name, counts and processes (the
//   shared cf_ram), but both exist in every elaboration of cf_soc: two clocks.
// * cf_tb_swap.sys_clk / cf_tb_swap.io_clk_i — named like the testbench
//   clocks, and (cf_sync is used in both orders) clocking the same process
//   declarations, but wired to the SoC's other port: cf_tb_swap.sys_clk is
//   the SoC's io clock. Only the ports they reach tell them apart.
module cf_sync (
    input  logic a_clk_i,
    input  logic b_clk_i,
    input  logic d_i,
    output logic q_o
);
  logic a_q, b_q;
  always_ff @(posedge a_clk_i) a_q <= d_i;
  always_ff @(posedge b_clk_i) b_q <= a_q;
  assign q_o = b_q;
endmodule

module cf_ram (
    input  logic clk0,
    input  logic d,
    output logic q
);
  always_ff @(posedge clk0) q <= d;
endmodule

module cf_cache_a (
    input  logic clk_i,
    input  logic en_i,
    input  logic d_i,
    output logic q_o
);
  logic gclk;
  assign gclk = clk_i & en_i;  // a gate, not an alias: gclk is a clock of its own
  cf_ram u_ram (.clk0(gclk), .d(d_i), .q(q_o));
endmodule

module cf_cache_b (
    input  logic clk_i,
    input  logic en_i,
    input  logic d_i,
    output logic q_o
);
  logic gclk;
  assign gclk = clk_i & en_i;
  cf_ram u_ram (.clk0(gclk), .d(d_i), .q(q_o));
endmodule

module cf_soc (
    input  logic sys_clk_i,
    input  logic io_clk_i,
    input  logic en_i,
    input  logic d_i,
    output logic q_o
);
  logic q0, q1, q2, q3;
  cf_sync u_up (.a_clk_i(sys_clk_i), .b_clk_i(io_clk_i), .d_i(d_i), .q_o(q0));
  cf_sync u_down (.a_clk_i(io_clk_i), .b_clk_i(sys_clk_i), .d_i(d_i), .q_o(q1));
  cf_cache_a u_ca (.clk_i(sys_clk_i), .en_i(en_i), .d_i(d_i), .q_o(q2));
  cf_cache_b u_cb (.clk_i(sys_clk_i), .en_i(en_i), .d_i(d_i), .q_o(q3));
  assign q_o = q0 ^ q1 ^ q2 ^ q3;
endmodule

module cf_tb_a (
    input  logic sys_clk,
    input  logic io_clk_i,
    input  logic d,
    output logic q
);
  cf_soc u_soc (.sys_clk_i(sys_clk), .io_clk_i(io_clk_i), .en_i(1'b1), .d_i(d), .q_o(q));
endmodule

module cf_fpga (
    input  logic fpga_clk,
    input  logic d,
    output logic q
);
  cf_soc u_soc (.sys_clk_i(fpga_clk), .io_clk_i(1'b0), .en_i(1'b1), .d_i(d), .q_o(q));
endmodule

module cf_tb_x (
    input  logic clk,
    input  logic d,
    output logic q
);
  always_ff @(posedge clk) q <= d;
endmodule

module cf_tb_y (
    input  logic clk,
    input  logic d,
    output logic q
);
  always_ff @(posedge clk) q <= ~d;
endmodule

module cf_tb_swap (
    input  logic sys_clk,
    input  logic io_clk_i,
    input  logic d,
    output logic q
);
  cf_soc u_soc (.sys_clk_i(io_clk_i), .io_clk_i(sys_clk), .en_i(1'b1), .d_i(d), .q_o(q));
endmodule
