// Black boxes in a loop (g) and an instance array (u_arr) on nets of top, and
// one on a net each iteration of h declares.
module top(input logic ca, cb, d, e, f, output logic q, r, output logic [1:0] w, x, y, z);
  logic a, b;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) q <= a;
  always_ff @(posedge ca) b <= e;
  always_ff @(posedge cb) r <= b;
  for (genvar i = 0; i < 2; i++) begin : g
    bbcell u_bb (.A(a), .Y(x[i]));
  end
  bbcell u_arr [1:0] (.A(b), .Y(y));
  for (genvar i = 0; i < 2; i++) begin : h
    logic n;
    always_ff @(posedge ca) n <= f;
    always_ff @(posedge cb) w[i] <= n;
    bbcell u_in (.A(n), .Y(z[i]));
  end
endmodule
