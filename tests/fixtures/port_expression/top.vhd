-- One instance whose port map the tests of #520 edit: `a_q`, `v` and `s` are
-- launched by ca, `q` is captured by cb.
library ieee; use ieee.std_logic_1164.all;
entity cap is
  port (cb, d : in std_logic; q : out std_logic);
end entity;
architecture r of cap is begin
  process (cb) begin
    if rising_edge(cb) then q <= d; end if;
  end process;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity sync is
  port (cb, d : in std_logic; q : out std_logic);
end entity;
architecture r of sync is
  signal m : std_logic;
begin
  m <= d when rising_edge(cb);
  q <= m when rising_edge(cb);
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity rcap is
  port (cb, rst_n, d : in std_logic; q : out std_logic);
end entity;
architecture r of rcap is begin
  q <= '0' when rst_n = '0' else d when rising_edge(cb);
end architecture;

library ieee; use ieee.std_logic_1164.all;
package sel_pkg is
  constant BIT : integer := 1;
end package;

library ieee; use ieee.std_logic_1164.all;
entity top is
  port (ca, cb, d, en : in std_logic; q : out std_logic);
end entity;
architecture r of top is
  type rec_t is record
    a : std_logic;
    b : std_logic_vector(1 downto 0);
  end record;
  signal a_q, t, x, y, a : std_logic;
  signal v : std_logic_vector(3 downto 0);
  signal s, w : rec_t;
begin
  process (ca) begin
    if rising_edge(ca) then
      a_q <= d;
      v <= v(2 downto 0) & d;
      s.a <= d;
      s.b <= d & d;
    end if;
  end process;
  u : entity work.cap port map (cb => cb, d => a_q, q => q);
end architecture;
