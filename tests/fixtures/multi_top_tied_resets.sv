// #201 (the reset twin of #180's tied-clock testbench): a testbench ties a
// DUT's two reset formals to its one reset, while the real top drives them
// from two resets. Each formal alone binds distinct nets only under different
// tops, but through the shared testbench net they chain the top's two resets
// into one alias root; the per-instance view keeps them apart.
module trd_dut (
    input  logic clk_i,
    input  logic core_rst_ni,
    input  logic cpu_rst_ni,
    input  logic d_i,
    output logic q_o
);
  logic a_q;
  always_ff @(posedge clk_i or negedge core_rst_ni) begin
    if (!core_rst_ni) a_q <= 1'b0;
    else              a_q <= d_i;
  end
  always_ff @(posedge clk_i or negedge cpu_rst_ni) begin
    if (!cpu_rst_ni) q_o <= 1'b0;
    else             q_o <= a_q;
  end
endmodule

module trd_soc_top (
    input  logic clk_i,
    input  logic core_rst_n,
    input  logic cpu_core_rst_n,
    input  logic d_i,
    output logic q_o
);
  trd_dut u_dut (
      .clk_i(clk_i), .core_rst_ni(core_rst_n), .cpu_rst_ni(cpu_core_rst_n),
      .d_i(d_i), .q_o(q_o)
  );
endmodule

module tb_trd_dut (
    input  logic clk_i,
    input  logic rst_n,
    input  logic d_i,
    output logic q_o
);
  trd_dut u_dut (.clk_i(clk_i), .core_rst_ni(rst_n), .cpu_rst_ni(rst_n), .d_i(d_i), .q_o(q_o));
endmodule
