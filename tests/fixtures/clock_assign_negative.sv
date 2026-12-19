// #198 negatives: only a whole-net copy on a clock path aliases two nets.
// Every clock below must stay its own domain, so each crossing is reported.
module cn_regs(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module cn_top #(parameter string IMPL = "STUB") (
    input  logic       clk,
    input  logic       en,
    input  logic [1:0] clks,
    input  logic       d,
    output logic       q_gated,
    output logic       q_sel,
    output logic       q_gen,
    output logic       q_case,
    output logic       q_data
);
  logic gated, sel, gen_clk, case_clk;
  logic x0, x1, x2, x3, x4;
  // An operator: not the same net (nor gated, #216: `en` is an undriven input).
  assign gated = clk & en;
  // A select: one bit of a vector is not the vector.
  assign sel = clks[0];
  // A conditional generate: not elaborated, so not taken as fact (a stub PLL
  // passes its reference through; a real one does not).
  if (IMPL == "STUB") begin : g_stub
    assign gen_clk = clk;
  end
  generate
    case (IMPL)
      "STUB":  begin : g_case assign case_clk = clk; end
      default: begin : g_other assign case_clk = 1'b0; end
    endcase
  endgenerate
  cn_regs u_src(.clk(clk), .d(d), .q(x0));
  cn_regs u_gated(.clk(gated), .d(x0), .q(q_gated));
  cn_regs u_sel(.clk(sel), .d(x0), .q(q_sel));
  cn_regs u_gen(.clk(gen_clk), .d(x0), .q(q_gen));
  cn_regs u_case(.clk(case_clk), .d(x0), .q(q_case));
  // A data copy: never merges two data nets (the crossing stays reported on
  // the net the reader reads, not on an alias root).
  logic data_cp;
  assign data_cp = x0;
  cn_regs u_data(.clk(clks[1]), .d(data_cp), .q(q_data));
endmodule
