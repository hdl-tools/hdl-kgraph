// #767: `y` gets the bit of `ca` through a variable of the process only. `z` names the same
// vector, but only its bit of `cb`.
module top(input logic ca, cb, input logic [3:0] d, output logic q, r);
  logic [3:0] v;
  logic y, z;
  always_ff @(posedge ca) v[1:0] <= d[1:0];
  always_ff @(posedge cb) v[3:2] <= d[3:2];
  always_comb begin
    automatic logic t;
    t = v[1];
    y = t;
    z = v[2];
  end
  always_ff @(posedge cb) begin
    q <= y;
    r <= z;
  end
endmodule
