-- leaf: n launched on ca, read on cb (unsynchronized); two copies u_x.y_z and u_w.y_z.
library ieee; use ieee.std_logic_1164.all;
entity leaf is port (ca, cb, d : in std_logic; q : out std_logic); end entity;
architecture rtl of leaf is
  signal n : std_logic;
begin
  process (ca) begin if rising_edge(ca) then n <= d; end if; end process;
  process (cb) begin if rising_edge(cb) then q <= n; end if; end process;
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity top is port (ca, cb : in std_logic; d, q : inout std_logic_vector(1 downto 0)); end entity;
architecture rtl of top is
begin
  gen_blk : for i in 0 to 1 generate
    u_s : entity work.leaf port map (ca => ca, cb => cb, d => d(i), q => q(i));
  end generate;
end architecture;
