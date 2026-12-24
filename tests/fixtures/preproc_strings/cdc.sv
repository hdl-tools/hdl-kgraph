// #485: the text of URL holds a quote and two slashes; the assignment behind the string is code.
`define URL "http://example.com/errata"
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) begin
    $display("see `URL"); q <= a_q;
  end
endmodule
