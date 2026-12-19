// #180: a testbench ties a DUT's two clock formals to its one clock, while
// the real top drives them from two asynchronous clocks. Each formal alone
// binds distinct nets only under different tops, but through the shared
// testbench net they chain the top's two clocks into one alias root.
module tied_dut (
    input  logic core_clk_i,
    input  logic cpu_clk_i,
    input  logic d_i,
    output logic q_o
);
  logic a_q, b_q;
  always_ff @(posedge core_clk_i) a_q <= d_i;
  always_ff @(posedge cpu_clk_i) b_q <= a_q;
  assign q_o = b_q;
endmodule

module tied_soc_top (
    input  logic core_clk,
    input  logic cpu_core_clk,
    input  logic d_i,
    output logic q_o
);
  tied_dut u_dut (.core_clk_i(core_clk), .cpu_clk_i(cpu_core_clk), .d_i(d_i), .q_o(q_o));
endmodule

module tb_tied_dut (
    input  logic clk_i,
    input  logic d_i,
    output logic q_o
);
  tied_dut u_dut (.core_clk_i(clk_i), .cpu_clk_i(clk_i), .d_i(d_i), .q_o(q_o));
endmodule
