// #753: instances of one module that select different bits by a parameter. `w[1:0]` is
// written on `ca`, `w[3:2]` on `cb`, and all of them read on `cb`.
module rx #(parameter int K = 0) (input logic c, input logic [3:0] w, output logic q);
  logic s;
  always_ff @(posedge c) begin s <= w[K]; q <= s; end
endmodule

module top(input logic ca, cb, input logic [3:0] d, output logic [1:0] q);
  logic [3:0] w;
  always_ff @(posedge ca) w[1:0] <= d[1:0];
  always_ff @(posedge cb) w[3:2] <= d[3:2];
  rx #(.K(2)) u0 (cb, w, q[0]);
  rx #(.K(3)) u1 (cb, w, q[1]);
endmodule
