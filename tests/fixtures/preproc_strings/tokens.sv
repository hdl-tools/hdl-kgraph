// #485: an escaped quote before the name, a string over two lines, one in a macro's text,
// and strings in macro quotes, which are substituted.
`define URL "http://example.com/errata"
`define N 3
`define SEE $display("see `URL")
`define SHOW(x) $display(`"x is `N`", `URL)
module tokens(input logic clk_a, input logic clk_b, input logic d, output logic [3:0] q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) begin
    $display("\"see\" `URL"); q[0] <= a_q;
    $display("see \
      `URL"); q[1] <= a_q;
    `SEE; q[2] <= a_q;
    `SHOW(a_q); q[`N] <= a_q;
  end
endmodule
