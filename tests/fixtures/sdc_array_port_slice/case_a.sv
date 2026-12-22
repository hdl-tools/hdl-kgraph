// #369 Case A: per-element buses (aa, qa are [1:0] for 2x 1-bit ports;
// aa2, qa2 are [3:0] for 2x 2-bit ports; qp is [N-1:0] for N-element array).
module sync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module sync2(input logic clk, input logic [1:0] d, output logic [1:0] q);
  always_ff @(posedge clk) q <= d;
endmodule

module psync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module top #(parameter int N = 2) (
    input logic clk_a, input logic clk_b, input logic d,
    output logic [1:0] qa, output logic [3:0] qa2, output logic [N-1:0] qp);
  logic [1:0] aa;
  logic [3:0] aa2;
  logic [N-1:0] ap;
  always_ff @(posedge clk_a) begin
    aa <= {d, ~d};
    aa2 <= {d, ~d, d, ~d};
    ap <= {d, ~d};
  end
  sync u_arr [1:0] (.clk(clk_b), .d(aa), .q(qa));
  sync2 u_arr2 [1:0] (.clk(clk_b), .d(aa2), .q(qa2));
  psync u_parr [N-1:0] (.clk(clk_b), .d(ap), .q(qp));
endmodule
