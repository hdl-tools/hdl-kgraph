// Nets declared in an outer loop o, a named block on, and an inner loop i;
// the black boxes are in i.
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q, output logic [3:0] r, y, z);
  for (genvar k = 0; k < 2; k++) begin : o
    logic a;
    always_ff @(posedge ca) a <= d[k];
    always_ff @(posedge cb) q[k] <= a;
    if (1) begin : on
      for (genvar j = 0; j < 2; j++) begin : i
        logic b;
        always_ff @(posedge ca) b <= d[k];
        always_ff @(posedge cb) r[2*k+j] <= b;
        bbcell u_a (.A(a), .Y(y[2*k+j]));
        bbcell u_b (.A(b), .Y(z[2*k+j]));
      end
    end
  end
endmodule
