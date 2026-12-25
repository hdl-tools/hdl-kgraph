// False paths on some bits of a vector (#692): `w` crosses bit by bit, whole,
// in a generate loop and through a module's port.
module fsub(input logic cb, input logic [3:0] d, output logic q, output logic r);
  always_ff @(posedge cb) q <= d[0];
  always_ff @(posedge cb) r <= d[3] & d[2];
endmodule
module top(input logic ca, cb, input logic [3:0] i, output logic x, y, output logic [3:0] z,
           output logic [1:0] g, output logic [1:0] o);
  logic [3:0] w;
  logic m [2];
  logic n;
  always_ff @(posedge ca) w <= i;
  always_ff @(posedge ca) begin m[0] <= i[0]; m[1] <= i[1]; end
  always_ff @(posedge cb) x <= w[0];
  always_ff @(posedge cb) y <= w[1];
  always_ff @(posedge cb) z <= w;
  always_ff @(posedge cb) n <= m[1];
  for (genvar k = 0; k < 2; k++) begin : gg
    always_ff @(posedge cb) g[k] <= w[k + 2];
  end
  fsub u (.cb, .d(w), .q(o[0]), .r(o[1]));
endmodule
