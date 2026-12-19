// #239: the same snippets fed from m (clk_b) instead of a.
// Each module is the issue's template with one snippet; x crosses nothing.

module gt_gen_m(input logic clk_a, clk_b, input logic [7:0] d, m_i, output logic [7:0] q);
  logic [7:0] a, m, x;
  always_ff @(posedge clk_a) a <= d;
  always_ff @(posedge clk_b) m <= m_i;
  genvar g; for (g=0; g<8; g++) begin : gg and u(x[g], m[g], m[g]); end
  always_ff @(posedge clk_b) q <= x;
endmodule

module gt_bit_m(input logic clk_a, clk_b, input logic [7:0] d, m_i, output logic [7:0] q);
  logic [7:0] a, m, x;
  always_ff @(posedge clk_a) a <= d;
  always_ff @(posedge clk_b) m <= m_i;
  and u1(x, m, m);
  always_ff @(posedge clk_b) q <= x;
endmodule

module gt_task_m(input logic clk_a, clk_b, input logic [7:0] d, m_i, output logic [7:0] q);
  logic [7:0] a, m, x;
  always_ff @(posedge clk_a) a <= d;
  always_ff @(posedge clk_b) m <= m_i;
  task automatic tk(input logic [7:0] v, output logic [7:0] o); o = v ^ 8'h1; endtask
  always_comb begin tk(m, x); end
  always_ff @(posedge clk_b) q <= x;
endmodule

module gt_func_m(input logic clk_a, clk_b, input logic [7:0] d, m_i, output logic [7:0] q);
  logic [7:0] a, m, x;
  always_ff @(posedge clk_a) a <= d;
  always_ff @(posedge clk_b) m <= m_i;
  function automatic logic [7:0] f(); return m ^ 8'h5a; endfunction
  always_comb begin x = f(); end
  always_ff @(posedge clk_b) q <= x;
endmodule
