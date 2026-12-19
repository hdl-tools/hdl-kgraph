// #239: resets through gate primitives and functions.
// gr_buf: a reset buffered through a `buf` primitive is one reset group (as
// `assign rst_buf_n = rst_n;`, #201).
// gr_rdc: a soft reset launched in clk_a reaches clk_b flops through an `and`
// gate (q) and through a function that reads it (r): two RDC entries.
module gr_buf(input logic clk_i, rst_n, d_i, output logic q_o, r_o);
  logic rst_buf_n;
  buf b1(rst_buf_n, rst_n);
  always_ff @(posedge clk_i or negedge rst_n) if (!rst_n) q_o <= 1'b0; else q_o <= d_i;
  always_ff @(posedge clk_i or negedge rst_buf_n) if (!rst_buf_n) r_o <= 1'b0; else r_o <= d_i;
endmodule

module gr_rdc(input logic clk_a, clk_b, por_n, d, output logic q, r);
  logic soft_rst_q, rst_and_n, rst_fn_n;
  function automatic logic soft_n();
    return por_n & soft_rst_q;
  endfunction
  always_ff @(posedge clk_a) soft_rst_q <= d;
  and a1(rst_and_n, por_n, soft_rst_q);
  always_comb rst_fn_n = soft_n();
  always_ff @(posedge clk_b or negedge rst_and_n) if (!rst_and_n) q <= 1'b0; else q <= d;
  always_ff @(posedge clk_b or negedge rst_fn_n) if (!rst_fn_n) r <= 1'b0; else r <= d;
endmodule
