// #239: gate primitives, task outputs and functions reading module signals.
// Each module is the issue's template with one snippet; x crosses clk_a -> clk_b.

module gt_gen(input logic clk_a, clk_b, input logic [7:0] d, m_i, output logic [7:0] q);
  logic [7:0] a, m, x;
  always_ff @(posedge clk_a) a <= d;
  always_ff @(posedge clk_b) m <= m_i;
  genvar g; for (g=0; g<8; g++) begin : gg and u(x[g], a[g], m[g]); end
  always_ff @(posedge clk_b) q <= x;
endmodule

module gt_bit(input logic clk_a, clk_b, input logic [7:0] d, m_i, output logic [7:0] q);
  logic [7:0] a, m, x;
  always_ff @(posedge clk_a) a <= d;
  always_ff @(posedge clk_b) m <= m_i;
  and u1(x, a, m);
  always_ff @(posedge clk_b) q <= x;
endmodule

module gt_task(input logic clk_a, clk_b, input logic [7:0] d, m_i, output logic [7:0] q);
  logic [7:0] a, m, x;
  always_ff @(posedge clk_a) a <= d;
  always_ff @(posedge clk_b) m <= m_i;
  task automatic tk(input logic [7:0] v, output logic [7:0] o); o = v ^ 8'h1; endtask
  always_comb begin tk(a, x); end
  always_ff @(posedge clk_b) q <= x;
endmodule

module gt_func(input logic clk_a, clk_b, input logic [7:0] d, m_i, output logic [7:0] q);
  logic [7:0] a, m, x;
  always_ff @(posedge clk_a) a <= d;
  always_ff @(posedge clk_b) m <= m_i;
  function automatic logic [7:0] f(); return a ^ 8'h5a; endfunction
  always_comb begin x = f(); end
  always_ff @(posedge clk_b) q <= x;
endmodule
